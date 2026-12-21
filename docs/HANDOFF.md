# 新会话从这里开始

**当前分支 `feat/references`：已发布 cppgraph 0.6.0（提取器版本 23）；工作区有未提交修复，提取器版本 25（调用点计数/下钻、MCP schema 适配等）。** 本分支移除 `full` 变量数据流（`cppgraph dataflow`），新增基于 AST 引用的 `cppgraph references` / `cppgraph_references`；另有按需 Clang AST 查询 `cppgraph ast` / `cppgraph_ast`（`ast_query.py`）、声明/原型 `cppgraph declarations`、类型定义 `cppgraph type-definition` 与类型层次 `cppgraph type-hierarchy`；`standard` 仅保留间接调用点和证据，因准确率不足已移除 `callable_flow`。数据库不做跨版本兼容，旧索引须重新运行 `cppgraph index`，命名目标重新指定构建参数。升级步骤见 [变更记录](../CHANGELOG.md)。0.5.3 的优化记录见 [0.5.3 验证](VALIDATION-0.5.3.md)。先看用户当前请求，再决定需要阅读的文件。

0.6.0 全量回归使用 Python 3.15.2，PATH 包含 Arm GNU、CMake 和 Ninja，执行 `python -m pytest -q --tb=short -rs` 并指定独立临时目录，200 passed，0 skipped，49.73 秒。覆盖首次中断恢复、旧库重建回滚、MCP 小预算 JSON、批量符号映射与诊断筛选。局部性能数据见 [基准](BENCHMARKS.md)。

Windows x64 的 0.6.0 wheel 内置 libclang 18.1.1，SHA256 为 `d5348e5c2b98ef7f026e34a2587d571d1abd38509ae79c56339f07e0f745b89d`。独立环境离线安装、中文帮助和 C 调用查询通过。

## 恢复现场

在仓库根目录执行以下只读检查，遵循 [AGENTS.md](../AGENTS.md) 中的 CodeGraph 规则。

```powershell
git status -sb
git diff --stat
git diff --cached --stat
git ls-files --others --exclude-standard
git log -1 --oneline
python -m cppgraph version
python -m cppgraph help index --cn
```

若 Windows 的 `python` 只是应用执行别名且无法启动，参考 [解释器检查](DEVELOPMENT.md)。

0.5.0 的源码、测试和交接文档一同提交在 `feat/dataflow` 分支，前一提交 `37af892` 对应 0.2.1。用 `git log -1 --oneline -- docs/HANDOFF.md` 检查交接记录的最近更新。切换模型时继续打开同一工作区。换机前用 `git status -sb` 核对本地分支与上游的差异，另查未跟踪文件，不要假定远程已同步。

## 当前能力与最近验证

- 工程范围为 C/C++，Python 3.11+，libclang、SQLite、CLI 和 stdio MCP。主要目标是可靠地向 AI 提供定位、调用、依赖、数据流及改动影响证据。禁止为外部评测工程设置特殊规则。
- 新 CLI 索引默认 standard（basic / standard 两种模式）。基础图、可调用对象证据和引用索引分层。已实现流式解析、断点恢复、进度、日志、双语帮助与命名目标。旧 `--dataflow` 与 `full` 变量数据流模式已移除。
- 0.5.0 增加目标隔离、显式 GCC 探测、原生虚方法重写关系、GCC 模板体解析与调用证据分页优化。老库下次 index 会因提取器版本变化触发重建。测试旧库请先备份，避免覆盖比较基线。
- 上次功能回归为 **166 passed，44.79 秒**。独立环境离线安装 Windows x64 单文件 wheel 后验证了中文帮助、命名目标、3 个 TU 的解析和虚方法调用者。安装包位于本机 `dist/cppgraph-0.5.0-py3-none-win_amd64.whl`，dist 被 Git 忽略。该制品早于本次文档整理。
- 0.5.1：把 STM32Cube bundles 中的 CMake 4.4.0、Ninja 1.13.2、Arm GNU 14.3.1 的 bin 目录加入当前进程 PATH 后，全量回归 **173 passed，0 skipped，42.62 秒**（不设 PATH 时为 170 passed、2 skipped）。两项 `test_gcc_build.py` 真实 C/C++ CMake+Ninja 构建通过。扩充了调用真值集、循环数据流边界、简单局部指针副本别名和增量全量差分；首次 call report 汇总 36.762 → 11.754 秒，但峰值内存 290.5 → 1299.7 MB；单 TU 删除后汇总 5 次复测中位数 1.419 秒（最初冷缓存 1.949 秒未复现）。诊断新增 libclang ranges、notes、fix-its、category、option 的 JSON 列，提取版本升到 13。已用该工具链对 fmt 12.2.2 做新构建目录的 GCC 全量核对：32 个选中 TU，29 success、3 partial、0 failed；3 个 partial 对应 bare-metal 缺 std::thread/std::mutex 的测试 TU，编译器同样失败。29/29 个成功 TU 的项目内 include 集合与 Ninja depfile 完全一致。另用 MSVC vcvars64 环境和 build-msvc 编译库对 OpenCV 5.x（7c255ac）新库做了 742 TU 全量重建：676 success、66 partial、0 failed、7 missing，耗时 754.28 s，详情见验证记录。
- 0.5.1 wheel：`dist/cppgraph-0.5.1-py3-none-win_amd64.whl`，bundled libclang 18.1.1，SHA256 `5DE2AE5AB5F4A12E188BC6CC602612395D9A148FA4D5E11F517774B06A3A8C8A`；旧 `dist/cppgraph-0.5.0-py3-none-win_amd64.whl` 与 `dist/cppgraph-0.5.0-1-py3-none-win_amd64.whl` 保留。新包在干净 venv 离线安装，版本、中文帮助和 1 TU 原生解析 smoke 通过，EXTRACTION_VERSION=13。
- 0.5.3 wheel：`dist/cppgraph-0.5.3-py3-none-win_amd64.whl`，bundled libclang 18.1.1，SHA256 `3E095DC4DA9056AD6875D696E729185F56938108E97CE6A967778148EC8EA94D`（27,480,755 字节）。旧 0.5.2 wheel 保留。干净 venv 离线安装验证了版本 0.5.3、中文帮助、bundled libclang 和 1 TU smoke（2 nodes / 1 edge / 0 partial）。
- 0.5.2 wheel：`dist/cppgraph-0.5.2-py3-none-win_amd64.whl`，bundled libclang 18.1.1，SHA256 `45756988650F71E5958608EC5EF0BEB79A7A404EE311A90A1EB586B505C87A47`（27,480,246 字节）。旧 0.5.1 wheel 保留。干净 venv 离线安装验证了版本 0.5.2、中文帮助、bundled libclang、1 TU toolchain-header smoke（2 nodes / 1 edge / 0 partial）、默认 diagnostics 隐藏提示和 `--origin toolchain` 展开。
- 性能数据覆盖旧 OpenCV 数据库副本的查询与汇总；另已完成 fmt GCC 和 OpenCV MSVC 两套当前源码的全量重建验证（见 [验证记录](VALIDATION-0.5.1.md)）。小样例的调用准确率不能外推。首次汇总与删除 TU 曾变慢，详情见 [基准](BENCHMARKS.md)。

- 0.5.2：新增工具链诊断分类，`EXTRACTION_VERSION=14`。libclang 解析追加 `-ferror-limit=0`；诊断按 `project` / `toolchain` 存入 `diagnostics.origin`。只有工具链诊断的 TU 不再计为 partial；`status` 显示 `Toolchain diagnostics: ... (warning; not project errors)` 并提示 `cppgraph diagnostics --origin toolchain`。`diagnostics` 默认只显示 project，`--origin toolchain|all` 和 `--group-by origin` 用于展开，MCP schema 已同步。全量回归 **177 passed, 55.55 s**。STM32F407_LED 重索引后 26 success / 0 partial，1573 nodes / 722 edges，toolchain diagnostics 555 in 22 TUs；节点和边数量与改动前一致。旧库由提取版本变化触发重建。
- 0.5.3：`_operator_text()` 改用 libclang binary operator kind API（失败回退 token 扫描），`EXTRACTION_VERSION=15`。全量回归 **178 passed, 42.23 s**；0.5.3 wheel 的 OpenCV 742 TU 全量重建 **755.36 → 502.31 s（−33.50%）**，676 success / 66 partial / 0 failed，节点、边、诊断一致，callable_flows 387,797 → 397,351。已提交发布。
- `feat/references`（提取器版本 21）：移除 `variable_events`/`variable_flows` 和 `cppgraph dataflow`（含 `--mode full`）；`dataflow_extract.py` 改名 `callable_flow.py`，只给 standard 间接调用候选用。新增 `symbol_refs`、`ref_targets` 表与 AST 引用采集，`cppgraph references SYMBOL` / MCP `cppgraph_references` 可按函数、类型、字段、全局和局部变量列出引用位置和源码片段。旧 full 索引下一次 index 会按 standard 重建。新增 `cppgraph ast` / MCP `cppgraph_ast`（`ast_query.py`）：按符号、文件或源码行用 libclang 按需重解析一个 TU，输出有深度/节点上限的 Clang AST cursor 树（只读）。新增 `cppgraph declarations` / `cppgraph_declarations`、`cppgraph type-definition` / `cppgraph_type_definition`、`cppgraph type-hierarchy` / `cppgraph_type_hierarchy`；提取阶段用 `node_records` 保留同一 USR 的声明与定义 variants（同一 TU 中也可查声明/原型）。全量回归 **179 passed, 44.16 s**（移除 dataflow 测试，新增 references、ast、symbol_navigation 边界/升级测试）。
- 2026-12-20 OpenCV 全量验证见 [VALIDATION-references](VALIDATION-references.md)：引用去重后 734.83 s / 6.10 GB；再把 edges、unresolved_calls、symbol_refs 的文本列字典化为 text_ids 整数 ID（保留同名文本视图）后 **656.97 s / 1.66 GB**；修掉 owner bitmask 用大 text_ids 导致的 7.82 GB 峰值后 peak_bytes 2.71 GB。对 0.5.3 源码基线 572.71 s / 5.59 GB 为 +14.7% 时间 / −70.3% 存储。742 TU 逐 TU计数一致、25/25 查询正常；25 条查询 mean 0.027 s。全量回归 179 passed in 44.62 s。提取器版本 19。
- 2026-12-20 v20（callable / owner 压缩）：callable_flows 字典化为 callable_flows_by_id（同名文本视图）；删除 callable_owners、node_owners，owners 内联到 callable_flows_by_id 和 node_variants；translation_units 加 node_bits/flow_bits 反向 bitset 以加速 delete_tu。OpenCV：1.66→1.25 GB（−25.0%），656.97→654.83 s（−0.3%），peak 2.68 GB；25 查询 mean 0.030 s / max 0.166 s；179 passed in 43.43 s；提取器版本 20。
- 2026-12-20 v21：ref_targets.id 改 text_ids 整数（find_ref_targets 仍返回 USR 文本）；edges_by_id 改 WITHOUT ROWID 并删 ix_edges_kind；includes 字典化为 includes_by_id + 同名文本视图。OpenCV：1.25→1.11 GB（−10.9%，对 0.5.3 基线 −80.1%）；654.83→650.23 s（−0.7%）；25 查询 mean 0.020 s / max 0.157 s；179 passed in 43.29 s；提取器版本 21。
- 2026-12-20 v22：移除 callable_flow 候选分析（callable_flow.py、callable_flows 表/视图、flow_bits、_pointer_targets、candidate relation / include_candidates）。保留 unresolved 间接调用点与 AST 证据，不再推断候选目标。OpenCV：650.23→463.43 s（−28.7%，相对 0.5.3 基线 −19.1%）；1.11→0.95 GB（−14.8%，对基线 −83.1%）；25 查询 mean 0.013 s / max 0.070 s；171 passed in 41.05 s；提取器版本 22。
- 2026-12-20 MCP 项目解析：安装配置默认项目无关（不写 --db）；新增 initialize rootUri/workspaceFolders + MCP roots/list 自动选项目、每个工具可选 projectPath 及按项目 Query 缓存；Claude 本地写 .mcp.json，Codex 本地写 .codex/config.toml，DSH 只写用户级共享项目无关配置。测试 174 passed in 41.93 s（无提取版本变更，仍为22）。
- 2026-12-20 MCP 命令合并：删除 agent / install / uninstall；新增 `cppgraph mcp reload`（重新注册）和 `cppgraph mcp uninstall`（移除，含旧 local/project 清理）；只写用户级配置，不再有 --local/--global。`cppgraph init` 在交互终端成功后会询问注册哪些客户端（可跳过，非交互自动跳过，--no-mcp 禁用）。全量 180 passed in 41.77 s。
- 2026-12-20 CodeDiff + `cppgraph change-impact` MVP：新建独立 CodeDiff wheel（unified diff、schema v1 JSON、changed_ranges、二进制/忽略/统计）；cppgraph 新命令读取 CodeDiff JSON，把变更新侧行映射到符号，并输出反向 calls/registers/overrides 候选、include dependents/tests/TUs、warnings 和 coverage_note。新增 4 个集成测试；全量 cppgraph 184 passed in 43.31 s，CodeDiff 11 passed；无提取版本变化。
- 2026-12-20 `cppgraph_change_impact` MCP 工具：必填 diff（CodeDiff JSON 路径），支持 projectPath/depth/limit/max_symbols；默认 max_chars=12000，超出预算返回合法精简 JSON（truncated）。新增 code-change-impact-review Skill（CodeDiff CLI → MCP），已安装到用户 skills 并在项目 `.agents/skills` 保存；真实 MCP stdio 端到端测试通过；全量 192 passed in 47.16 s（CodeDiff 11 passed）。另扩了 5 类 C/C++ 变更场景（header 声明、虚函数重写、新增函数、删除-only hunk、注释修改），并修复 header 声明走 `node_variants` 映射。

## 按任务选入口

| 想做什么 | 先读 | 接着核对 |
|---|---|---|
| 理解模块和写库顺序 | [架构](ARCHITECTURE.md) | [索引调度](../cppgraph/indexer.py)、[存储](../cppgraph/store.py) |
| 查为什么这样设计 | [设计决策](DECISIONS.md) | 文中的测试及替代方案边界 |
| 修改代码、测试或打包 | [开发指南](DEVELOPMENT.md) | [项目元数据](../pyproject.toml) |
| 复测性能或调用准确性 | [基准](BENCHMARKS.md) | [多目标验证](BUILD-TARGETS.md)、[查询验证](QUERY-RELIABILITY.md) |
| 讨论接下来做什么 | [路线图](ROADMAP.md) | 每项的复现条件与验收标准 |
| 使用工具或排障 | [安装教程](TUTORIAL.md)、[命令手册](USAGE.md) | `python -m cppgraph help <命令> --cn` |

## 下次更新此页

替换已经过时的快照，长期原则留在 AGENTS.md，性能明细放到基准或独立报告。需要跨会话继续任务时，可以直接填写下面几行。

```text
目标与用户约束
当前分支、HEAD、版本、未提交及未跟踪内容
已完成的改动与涉及模块
已执行的命令、结果、跳过项和制品位置
未解决的问题、复现步骤与限制
下一步可执行动作及验收条件
```
