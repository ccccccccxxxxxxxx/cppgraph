# cppgraph 架构与数据路径

[交接入口](HANDOFF.md) · [设计决策](DECISIONS.md) · [开发指南](DEVELOPMENT.md)

## 一次索引如何产生

```text
CLI index / watch
  → 项目配置 + 编译命令 + 目标筛选 + 补充源文件
  → 归一化参数、选择 TU、检测变更及受影响头文件
  → Python 工作进程加载 libclang，解析 AST 和包含关系
  → 每个 TU 的结果经压缩检查点交给单个写入端
  → SQLite 主事务更新归属、图边、诊断、汇总和统计
  → 提交后，CLI 和 MCP 通过 Query 只读查询
```

TU 是按某套编译参数解析的翻译单元。一个头文件可能同时属于多个 TU，宏或包含顺序改变时证据也可能不同。

| 阶段 | 代码入口 | 修改时关注 |
|---|---|---|
| 配置与输入 | [project.py](../cppgraph/project.py)、[config.py](../cppgraph/config.py)、[cli.py](../cppgraph/cli.py) 的 `_build_inputs` | 项目根、数据库路径、目标、编码、模式、命令行覆盖配置 |
| 编译命令 | [compdb.py](../cppgraph/compdb.py) 的 `load_compile_db`、`_normalize_args`，以及 [toolchain.py](../cppgraph/toolchain.py) | 工作目录、响应文件、源文件去重、参数摘要、显式 GCC 探测 |
| 其他输入 | [extra_sources.py](../cppgraph/extra_sources.py)、[macros.py](../cppgraph/macros.py)、[keil.py](../cppgraph/keil.py) | 标记推测参数，分清工程导入、构建目标和编译器三元组 |
| 增量调度 | [indexer.py](../cppgraph/indexer.py) 的 `_load_entries`、`index_project`、`_index_project` | 文件状态、参数变化、缺失头恢复、失败重试、模式和提取版本变化 |
| 执行和恢复 | [stream.py](../cppgraph/stream.py) 的 `scheduled`、`stream`、`restore` 和 [progress.py](../cppgraph/progress.py) | 进程资源、超时、检查点有效性、进度与日志 |
| 语义提取 | [extract.py](../cppgraph/extract.py) 的 `parse_and_extract`、`_overridden_methods` | 符号 USR、引用、声明来源、原生 override、诊断、包含边 |
| 间接调用与引用 | [call_details.py](../cppgraph/call_details.py)、[extract.py](../cppgraph/extract.py) | 调用对象、重载候选、参数与返回值；间接调用只作为 unresolved 记录，不做候选目标推断；引用索引记录语义引用位置 |
| 存储与读取 | [store.py](../cppgraph/store.py) 的 `Store` | 建表、版本校验与重建、归属、删除、合并、聚合、遍历和只读访问 |
| 查询与呈现 | [query.py](../cppgraph/query.py) 的 `Query`、[reports.py](../cppgraph/reports.py) 的 `Reports` | 歧义、证据路径、分页、预算、完整性提示 |
| AST 按需查询 | [ast_query.py](../cppgraph/ast_query.py) 的 `ast_query` | 用编译库重新解析一个 TU，输出有深度/节点上限的 Clang cursor 树；只读、不改索引 |
| 对外接口 | [cli.py](../cppgraph/cli.py)、[mcp_server.py](../cppgraph/mcp_server.py)、[report_options.py](../cppgraph/report_options.py) | CLI 参数、MCP schema、默认值和校验、共享查询逻辑 |

## MCP 项目解析

MCP 的 CLI 管理入口统一为 `cppgraph mcp reload` / `cppgraph mcp uninstall`（`cppgraph init` 成功后可在交互终端询问客户端，非交互跳过；旧 agent/install/uninstall 已移除）。配置只写用户级并默认与项目无关（`args: ["-m", "cppgraph.mcp_server"]`，不写 `--db`）。`mcp_server.ProjectHub` 在 initialize 时读取客户端 `rootUri` / `workspaceFolders`；客户端声明 MCP roots 时发一次 `roots/list` 采用返回的 workspace root，否则回退到进程 cwd 向上查找 `.cppgraph`。每个 Query 工具接受可选的 `projectPath`（目录或文件），按解析后的项目根缓存独立 Query。没有默认项目时返回 `projectPath` 指引，不误用其他项目。显式 `--db` 仍可作为手动固定。Claude 本地写 `.mcp.json`、Codex 本地写 `.codex/config.toml`、DSH 用用户级 `cordis.patch.yml`（DSH 没有项目级层）。


## 从 CodeDiff 到影响候选

独立工具 CodeDiff 负责比较旧/新文件或目录，输出 unified diff 或 schema v1 JSON（文件状态、hunk、旧/新行号、`changed_ranges`）。新 CLI `cppgraph change-impact --diff change.json` 及 MCP 工具 `cppgraph_change_impact` 是确定性的适配层：把新侧变更行映射到 `nodes` 及 `node_variants` 中的最内层声明/定义（包括头文件里的原型），再用 `Store.family/bfs` 获取 `calls`/`registers`/`overrides` 反向候选及 `site` 证据，同时输出 include 层的 dependents/tests/TUs。它只提供静态候选，不做风险判断；危险规则属于 Skill。删除项和未索引文件以 warning 暴露，第一版不解析旧版本索引。实现见 [change_impact.py](../cppgraph/change_impact.py) 与 [change-impact 测试](../tests/test_change_impact.py)、[C/C++ 变更场景测试](../tests/test_change_impact_scenarios.py)。

## 索引模式

| 模式 | 保留的数据 | 常见用途 |
|---|---|---|
| basic | 符号、包含、调用、继承、编译诊断和基础未解析记录 | 降低分析成本 |
| standard | basic 加未解析调用的证据细节、引用索引 | 新 CLI 索引默认值 |

CLI 未显式选模式时优先沿用已有索引模式。直接调用 Python 的 `index_project` 默认参数为 `"standard"`，传 `mode=None` 才进入自动选择。`full` 变量数据流模式已移除。测试和基准应显式指定模式。切换模式会重建图。

## 数据库与一致性

默认图通常位于 `.cppgraph/graph.db`。命名目标使用 `.cppgraph/targets/graph-名称.db`，图旁的 `<数据库名>.resume/` 用于恢复。配置、索引、检查点和日志均可能携带敏感路径、符号、表达式及编译诊断。

| 数据 | 作用与约束 |
|---|---|
| `meta`、`files`、`translation_units`、`diagnostics`、`missing_headers` | 索引版本、构建输入、文件变化、TU 状态与缺失依赖。成功、部分成功、失败和缺失输入分别统计 |
| `node_variants`、`nodes` | 按 TU 保存符号变体归属（包括同一 USR 的声明和定义记录），`owners` 文本列保存稠密 translation_units.id 集合；合并为可查询节点，更新某个 TU 时保留其他 TU 仍持有的定义或声明 |
| `edges`、`includes` | `edges_by_id` 用 `text_ids` 整数 ID 存源/目标/类别/文件/TU，WITHOUT ROWID，同名 `edges` 视图供文本查询；`includes_by_id` 同样整数化并有同名文本 `includes` 视图。反向包含遍历保持同一 TU，避免把互斥的宏配置拼在一起 |
| `unresolved_calls` | `unresolved_calls_by_id` 用 `text_ids` 存 src/ref_name/file/tu/category/declaration，同名视图暴露文本列；保留源码位置、原因和候选相关信息 |
| `uc_facts`、`uc_locations`、`uc_seek`、`meta.call_catalog` | 证据聚合、位置聚合、原始分页起点和计数缓存。`call_catalog` 是 meta 表中的键。改动后核对原始行数、分组权重与不同 TU 数 |
| `symbol_refs`、`ref_targets` | 语义引用位置（Find All References），site 唯一、target/file 用 `text_ids`；`ref_targets.id` 也使用 text_ids 的整数 id（对外仍返回 USR 文本）。owners 为稠密 translation_units.id 的集合（不按 TU 重复 site）。 |

数据库不做跨版本兼容。Store 校验提取版本，拒绝查询版本不符的索引。index 在同一写事务中重建旧库并写入新图。主图通过一次事务对外发布。恢复日志独立提交，每个工作进程不直接写主图。中断时允许复用通过输入与文件状态校验的成功结果。`--force` 用于跳过恢复并重解析。失败 TU 可能保留上一次的图，查询需提示旧证据风险。索引模式迁移失败时检查回滚路径。

## 从问题定位到代码

- **查不到调用者**。先确认目标、模式、TU 状态和签名，再看 `Store.resolve`、`caller_targets`、`family`、`neighbors`、`bfs`。使用 `unresolved --category indirect` 检查调用位置。因准确率不足已移除 `callable_flow`，不推断函数指针的目标。
- **影响范围异常**。符号影响从 `Query.impact` 开始，文件影响从 `Query.affected` 和 `Store.affected_files` 开始。后者依赖实际记录的包含关系，测试文件识别使用路径启发式。
- **计数或分页异常**。从 `Reports.unresolved`、`page`、`Store.refresh_call_reports` 对照原表。筛选后的位置分组需要精确计算不同 TU 数。核对游标是否只消耗完整展示项。
- **CLI 和 MCP 输出不同**。比较 `report_options.options`、`mcp_server._dispatch` 和 CLI 对应处理器。MCP 有默认字符预算和展示级别。`show` 对应 `cppgraph_node`，`tree` 对应 `cppgraph_call_tree`。
