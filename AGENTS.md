# cppgraph 开发约定

本仓库开发的是 Python + libclang 的 C/C++ 静态分析工具。主要用户是通过 CLI 和 MCP 查询源码、评估改动影响的开发者与 AI。默认用中文与项目维护者沟通，代码标识符和原始编译诊断保持原文。

## 开始工作

1. 先读用户当前任务，运行 `git status -sb`、`git diff --stat` 和 `git diff --cached --stat`。未跟踪文件也可能是正在开发的核心模块。保留已有改动，不把工作区等同于最后一次提交。
2. 读 [交接记录](docs/HANDOFF.md)，再按任务查 [架构](docs/ARCHITECTURE.md)、[设计决策](docs/DECISIONS.md)、[开发与验证](docs/DEVELOPMENT.md)、[基准](docs/BENCHMARKS.md) 或 [路线图](docs/ROADMAP.md)。历史报告中的提案和版本号只适用于对应快照。
3. 以当前源码、测试和复现结果核对文档。项目根目录运行 `python -m cppgraph version`，避免把 PATH 中已安装的旧 wheel 当成正在修改的源码。只做用户授权的工作，路线图不自动构成本轮任务。

<!-- CODEGRAPH_START -->
## CodeGraph

In repositories indexed by CodeGraph (a `.codegraph/` directory exists at the repo root), reach for it BEFORE grep/find or reading files when you need to understand or locate code:

- **MCP tool** (when available): `codegraph_explore` answers most code questions in one call — the relevant symbols' verbatim source plus the call paths between them, including dynamic-dispatch hops grep can't follow. Name a file or symbol in the query to read its current line-numbered source. If it's listed but deferred, load it by name via tool search.
- **Shell** (always works): `codegraph explore "<symbol names or question>"` prints the same output.

If there is no `.codegraph/` directory, skip CodeGraph entirely — indexing is the user's decision.
<!-- CODEGRAPH_END -->

## 实现原则

- 仅面向 C/C++。以构建产生的 `compile_commands.json` 为依据，优先满足 GCC 和交叉编译场景。保留已有编译器与工程导入能力。用通用编译语义、AST 和证据解决问题，禁止按工程名、库名、芯片型号或样例路径打补丁。
- 默认在 Python 进程内用 libclang 解析。不要执行编译数据库中的任意命令，不生成明文源码副本。只有显式指定可信的 `--gcc-driver` 才探测编译器。不要为改善数字静默替换宏、吞掉错误或将不完整结果标为成功。
- 区分直接调用、虚派发、注册和未解析的间接调用，保留文件位置、TU 来源、推断性质及缺失证据。空结果不能证明没有影响。共享头依赖不能跨 TU 拼接；去重不能丢失原始计数或变体。
- CLI 与 MCP 共用查询语义。变更参数时同步工具 schema、英文和中文帮助、用法及测试。优先兼容，行为变化要说明迁移路径。索引语义变更需检查提取版本、缓存失效、增量与全量一致性。

- 因函数指针目标推断准确率不足，已移除 `callable_flow`。保留间接调用点、AST 证据和注册关系，禁止把注册或引用推断成实际调用，不恢复候选传播。
- SQLite 索引是可重建缓存，不做数据库跨版本兼容。按 `config.EXTRACTION_VERSION` 校验，版本缺失或不符时拒绝查询，索引时全量重建。不要添加旧表读取或逐列迁移分支。同版本保持增量更新、事务回滚和全量结果一致。

## 版本管理

- 打包前审查上个发布标签以来的全部变更，按最高变更级别定版。0.x 阶段修复与性能优化升补丁版，新增、移除功能或调整兼容性升次版本。稳定发布升至 1.0.0，之后不兼容变更升主版本。纯文档修改无需单独发布。
- 软件版本和提取版本独立。只有索引结构或提取语义改变才更新 `EXTRACTION_VERSION`。同步软件版本、安装示例、交接文档和 [变更记录](CHANGELOG.md)。
- 正式发布禁止不同内容复用同一版本号。核对标签、已有制品和 wheel 内部版本，记录 SHA256，离线安装验证。提交、打标签和推送分别遵循用户授权。

## 验证与交接

- 修复先补可复现的回归样例，优先小型、多 TU、同时有正例和反例的 C/C++ 工程。代码修改后先跑相关测试，再跑 `python -m pytest -q --tb=short -rs`。文档修改核对链接、命令及版本。报告实际执行、跳过和受阻项。
- 性能比较使用同一数据和参数、独立数据库副本，先验证计数及证据再报告耗时、内存和磁盘。MCP 调用成功不代表精度达标。
- 仅在用户要求时提交、推送、打包或发布。打包流程见 [开发指南](docs/DEVELOPMENT.md)，使用独立输出目录，保留旧 wheel。
- 任务结束时按需更新交接记录、决策、基准或路线图。仅记录后续开发需要的状态和证据，勿写入凭据、私有源码、机器专属绝对路径或临时会话标识。
