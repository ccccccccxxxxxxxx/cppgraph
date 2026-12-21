# CodeReview / cppgraph 会话整理

> 整理日期：2026-12-21（UTC+8）
> 来源：DeepSeek Harness 微信通道会话（DSH profile desktop；桌面侧栏标题为 Greeting），时间范围约 2026-12-20 01:59 ～ 2026-12-21 23:20。
> 范围：本会话中与 D:/Development/Codex/CodeReview（cppgraph）有关的功能讨论、实现、验证和交付。本文是整理稿，不是逐字转录。
> 本会话最后涉及的 cppgraph 提交是 27128d5。之后仓库中还有其它会话的后续提交（例如 0.6.0 相关工作）；本文不包含那些后续内容，继续工作前请先看当前 git log 和 docs/HANDOFF.md。

## 0. 结论速览

- 开发分支：feat/references（从 feat/dataflow / v0.5.3 切出并推送）。
- 方向调整：**不再继续不完整、成本高的 dataflow/变量指针传播**；改为面向 Agent 的静态导航与证据查询。
- 新能力：`references`、`ast`、`declarations`、`type-definition`、`type-hierarchy`，CLI 与 MCP 都有入口。
- CodeDiff 联动：变更行到符号的适配器 `cppgraph change-impact`（CLI）和 `cppgraph_change_impact`（MCP）。
- MCP：项目无关配置；通过 roots / workspaceFolders / projectPath 动态解析；注册命令统一为 `cppgraph mcp reload|uninstall`，`init` 成功后交互选择客户端。
- 大型工程压测（OpenCV，742 个成功/部分索引的 TU）：重做 references 存储和 owner 集合后，最终 v22 全流程 **463.43 s / 0.95 GB**；0.5.3 基线是 572.71 s / 5.59 GB（时间 −19.1%，存储 −83.1%）。
- 本会话最后一次全量测试：**192 passed in 47.16 s**。

## 1. dataflow 评估与方向调整

本会话前半段大量讨论（没有改代码的部分是调研/评审）：

- 现有 `--mode full` 的 dataflow 是建立在 libclang AST/源码顺序上的静态近似，覆盖局部变量、参数、字段、数组等，但遇到循环、指针别名、跨函数和 GCC 内建函数时可靠性不足。
- libclang 是 Clang 的 C 接口（AST/索引 SDK），不是数据流引擎；CFG、SSA、dataflow 等需要 Clang C++ API 或 GCC 插件路线。
- 也评估过 GCC plugin / Clang C++ 扩展、GCC→Clang 内建函数兼容表、wheel 打包、DLP 进程限制、不同 GCC 版本插件 ABI 等；这些都没有进入实现。
- 最终决定：**移除完整 dataflow**，只保留对 Agent 真正有用的引用、声明、类型、调用和影响面事实。

具体提交：

- `b37715d refactor: remove dataflow; add find-all-references`
  - 删除 `cppgraph dataflow`、`cppgraph_dataflow`、`--mode full`、`variable_events` / `variable_flows` 等；
  - `dataflow_extract.py` 改为 `callable_flow.py`，当时只留函数指针候选所需 pointer-only flow；
  - 新增 `references` / `cppgraph_references` 和 `symbol_refs` / `ref_targets` 表；extraction version 16。
- `aa13ef8 refactor: remove callable_flow candidate analysis`
  - 抽样发现间接调用候选准确率不高（OpenCV 抽查 100 条），且对 Agent 价值有限，**把 `callable_flow` 候选功能也整项删掉**；
  - 删除 `callable_flows_by_id` / `flow_bits`、`relation=candidate`、`include_candidates` 等；
  - `unresolved --category indirect` 和间接调用审计保留（只显示证据，不再给候选目标）；
  - extraction version 升到 **22**。

## 2. 面向 Agent 的导航功能

实现了 VSCode / Source Insight 那类菜单中**对 Agent 有意义**的查询；没有做源文件/头文件切换等纯编辑器操作。

| CLI | MCP 工具 | 用途 |
|---|---|---|
| `cppgraph references SYMBOL` | `cppgraph_references` | 所有引用位置、所在行片段；支持函数、方法、类型、字段、全局/局部变量，`--limit` / `--cursor` / `--detail summary` |
| `cppgraph declarations SYMBOL` | `cppgraph_declarations` | 声明/原型和定义位置；同 TU 的声明也保留，靠 `node_variants` 保存 |
| `cppgraph type-definition SYMBOL` | `cppgraph_type_definition` | 从符号声明类型找类型定义；指针/引用/数组会取元素类型 |
| `cppgraph type-hierarchy CLASS` | `cppgraph_type_hierarchy` | 沿 `inherits` 向上列基类、向下列派生类型；`--depth` / `--limit` |
| `cppgraph ast [SYMBOL \| --file FILE [--line N --column N]]` | `cppgraph_ast` | 按需重新解析一个 TU，输出 Clang cursor 树；`--depth` / `--limit` / `--max-chars` |

相关提交：

- `cc4017c feat: add on-demand Clang AST query for CLI and MCP`（AST 按需解析，只读，不写索引）。
- `22c0146 feat: add declaration, type definition and type hierarchy queries`（新增 `node_records` / `node_variants` 保存声明，extraction version 17）。
- `ccd4b82 fix: harden navigation queries and expand edge-case tests`：局部变量的 declarations / type-definition；修复引用类型 kind（LVALUEREFERENCE / RVALUEREFERENCE）；typedef/using/数组/多继承/菱形继承/命名空间/增量删除/旧索引升级测试等；当时全量 178 passed。
- `cc4017c` 时 170 passed；`22c0146` 时 173 passed。

已知边界 / 尚未专门验证的点（会话中列过）：type-definition 对模板、函数指针等边界的覆盖仍不完整；部分测试是后补的；实际使用应看 warnings。

## 3. CodeDiff 联动：change-impact

CodeDiff 生成 `change.json` 后，cppgraph 负责把新侧变更行映射到符号并给出静态影响证据：

```text
cppgraph change-impact --diff change.json --format json --output impact.json
```

- 读取 CodeDiff 的 JSON，按新侧行号映射到函数/方法/类型等符号；
- 同时查询 `nodes` 和 `node_variants`（修复了头文件原型只存在 node_variants 导致映射不到的问题）；
- 反向 `calls` / `registers` / `overrides` 查询，候选带 `via`、`edge_kind`、`site`、`confidence`、`virtual` 等证据；
- 输出 include 层 dependents、tests、TUs、warnings、coverage_note；
- 不直接下风险结论，不生成最终建议（由 Agent 按 Skill 做）。

MCP：`cppgraph_change_impact(diff, projectPath?, depth?, limit?, max_symbols?, max_chars?)`。默认 `max_chars=12000`，超出预算也返回合法 JSON（带 `truncated: true`），不会把 JSON 截断；复用 `change_impact.py`。

相关提交：

- `7dc1c3f feat: add change-impact adapter for CodeDiff reports`（CLI）
- `a5053c6 feat: expose change impact through MCP`
- `27128d5 fix: map header declarations and expand change scenarios`（新增 5 类 C/C++ 场景：头文件声明、虚函数重写、新增函数、只删一行、只改注释；全部测试 192 passed）

已知边界：只使用新版本索引；被删除的文件/符号无法用旧版本索引解析，删除-only hunk 用 `basis="hunk_context"` 弱回退并给 warning；目前不做重命名检测。

## 4. 存储和索引性能（OpenCV 压测）

问题起点：新 references 实现首次 OpenCV 全量测试变慢且数据库暴涨：

- 0.5.3 基线：**572.71 s / 5.59 GB**
- 新 references 初版：**2141.27 s / 21.55 GB**
- 根因：`symbol_refs` 按 `(target,file,line,col,tu)` 每个 TU 重复存，16,685,672 行实际只有 1,110,932 个唯一位置（约 15× 重复）；`insert_references` 1081.9 s。

主要优化和提交（按会话顺序）：

- `857ded9 perf: deduplicate reference sites and batch owner storage`：按 site 唯一，批量 owner 聚合；版本到 18；耗时 734.83 s / DB 6.10 GB。
- `42428d1 perf: dictionary-normalize edges, unresolved calls and references`
- `ecdd872 fix: keep reference owner bitmask dense to avoid memory spike`
- `69deb4c perf: compress callable flows and inline owner sets`
- `5fdd297 perf: shrink references, edges and includes storage`（ref_targets 数字 ID，edges WITHOUT ROWID + 删 ix_edges_kind，includes 字典化）
- `aa13ef8` 删掉 callable_flow 候选后又明显降本：v21 → v22：650.23 s → 463.43 s，1.11 GB → 0.95 GB。

最终（v22，742/742 TU 核心计数一致，`quick_check=ok`，25/25 查询正常）：

| 指标 | 0.5.3 基线 | v22 |
|---|---:|---:|
| 全流程时间 | 572.71 s | **463.43 s**（−19.1%） |
| 数据库大小 | 5.59 GB | **0.95 GB**（−83.1%） |

其它已验证：742 个 TU 的 state/nodes/edges/includes/unresolved/diagnostics 与基线一致；`foreign_key_check=0`、`freelist=0`。当时还讨论过 peak_bytes 高水位的排查方向（逐阶段采样、flush 后 gc），未见最终完全解决记录。

## 5. MCP 项目解析与注册命令改造

- `3b27532 feat: resolve MCP projects via roots and projectPath`
  - MCP server 增加 `ProjectHub`：初始化读 `rootUri` / `workspaceFolders`，支持 MCP `roots/list`，回退 cwd；
  - 所有查询工具新增可选 `projectPath`，缓存多个项目 Query；`cppgraph_help` 不需要 project；
  - 安装配置不再默认写 `--db`，同一份用户级配置服务所有项目。
- `4d2ddae feat: consolidate MCP registration into cppgraph mcp`
  - 删除 `cppgraph agent` / `cppgraph install` / `cppgraph uninstall`；
  - 新增 `cppgraph mcp reload` / `cppgraph mcp uninstall`，支持 `--client claude|codex|dsh|all`，不传时交互菜单；非交互必须显式指定；只操作用户级配置；
  - `cppgraph init` 成功后交互选择注册哪些客户端（可多选/跳过）；非交互自动跳过；新增 `--no-mcp`；`--db` 只在显式传入时固定数据库。
  - stdio server 仍通过 `python -m cppgraph.mcp_server` 启动。

## 6. 验证与交接

- 本会话最后 cppgraph 全量测试：**192 passed in 47.16 s**（此前各阶段有 168/170/173/178/179/171/180/187 等数字；数字随测试增删变化）。
- 相关 docs 已更新：`docs/VALIDATION-references.md`、`docs/VALIDATION-0.5.3.md`、`docs/HANDOFF.md`、`docs/USAGE.md`、`docs/ARCHITECTURE.md`、`docs/DECISIONS.md` 等。
- 提交推送：本会话的 feat/references 提交已推送到 origin（例如 `27128d5` 当时已 push）。

### 建议的续接入口

1. 先看当前 `git log --oneline -20`（可能已有其它会话的后续提交）和 `docs/HANDOFF.md`。
2. 看 `docs/VALIDATION-references.md` 了解 references 优化与测试范围。
3. 继续时沿用分支 `feat/references`；不要在微信通道的大杂烩会话里直接做大改，回到 CodeReview 工作区会话中做。
4. 不要恢复 dataflow 或 callable_flow 候选；如果要做，先重新评估需求。
5. 运行基线：`python -m pytest`（具体以仓库当前 README/AGENTS 为准）。
