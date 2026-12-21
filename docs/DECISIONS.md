# 设计决策记录

[交接入口](HANDOFF.md) · [架构](ARCHITECTURE.md) · [待验证方向](ROADMAP.md)

以下是当前实现采用的取舍。修改时先核对关联测试，记录改变的条件、兼容性和新证据。

## 01　保留真实编译环境和错误

Python 工作进程内加载 libclang，满足部分环境只有 Python 能读受保护源码的要求。以 C/C++ 编译命令为输入，按目录还原相对路径，保留影响解析的标准、宏、目标和优化设置。GCC 风格 C++ 命令在没有显式选择时启用即时模板解析。默认不执行编译库中的命令。显式可信 GCC 探测只提取目标和系统头搜索路径，不能证明内建宏或 ABI 完全一致。

遇到缺头、宏分支、目标指令或标准冲突时，优先核实构建产物、参数和头目录。保留原始诊断，不注入工程专用宏或针对某个文件忽略错误。诊断原因仅作启发式分类。对应 [编译参数测试](../tests/test_compdb.py) 和 [真实构建测试](../tests/test_gcc_build.py)。

## 02　每个命名构建目标使用独立图

同一源文件可能在不同构建目标下产生互斥的符号和依赖。索引及查询命令的 `--target NAME` 指定图名，`--output-glob` 选择编译命令，编译器参数 `--target=TRIPLE` 指定架构。`keil --target` 是导入时选择 Keil 工程目标。不要混用这些含义。

命名目标遇到同一源文件的冲突参数会报错，未命名旧用法保留首套配置并警告。MCP 进程绑定单个数据库。独立图会增加磁盘占用，尚无跨目标自动合并的结论。见 [目标隔离测试](../tests/test_build_targets.py)。

## 03　索引分层，失败与未启用要可见

MCP 注册只保留用户级配置：CLI 统一为 `cppgraph mcp reload` / `cppgraph mcp uninstall`，旧的 agent/install/uninstall 不再对外；`cppgraph init` 可在交互终端后置询问注册客户端，非交互跳过。

`basic` 和 `standard` 分别服务轻量查询与调用证据；`standard` 增加未解析调用的证据细节。旧的 `full` 变量数据流模式和 callable_flow 候选分析已移除，变量位置查询改用基于 AST 引用的 `references`（Find All References）。模式不足时返回启用方式。检查点用于恢复，读者看到的是已提交的主图。

覆盖率用已选 TU 为分母，分子为 success 加 partial。完整解析率只计 success。不存在的源文件、失败 TU 和有错误的部分解析分别报告。失败 TU 可能仍有旧图，不要把它作为最新证据。见 [资源和恢复测试](../tests/test_scaling.py)、[增量测试](../tests/test_incremental.py)。

## 04　符号身份与关系证据分开

Clang USR 优先标识符号，缺失时退回包含源码位置的标识。限定名可能仍有重载。明确签名匹配失败时不静默选择其他重载。签名不足以区分时，使用候选返回的完整 `id:…`。文件移动或工具链变化后重新确认 ID。

提取版本 12 通过 libclang 获取真实重写关系。旧图可能按类继承和方法名推断。即使知道重写关系，运行时分派仍不确定。注册函数指针、传递可调用参数和实际调用需要独立证据，不把 registered 写成直接调用。callable_flow 候选分析在提取版本 22 移除。包含路径需在同一 TU 内成立。见 [调用标注集](../tests/test_call_accuracy.py)、[可靠性测试](../tests/test_reliability.py)。

## 05　快速查询保留原始证据

跨 TU 重复调用以原始记录保存。默认按相同证据合并，位置视图另计不同 TU，`group_by=none` 保留逐条查询能力。显示项数、记录数、不同 TU 数和不同位置数各有含义。external、builtin、indirect、ambiguous、unknown 的总数不能直接用作错误率。

按文件比较证据，只有变化的文件才重算相关汇总。复用分类索引并用稀疏位置加快未过滤的原始分页，代价包括首次建表、真实删除和共享头全变动时的重算成本。见 [分页测试](../tests/test_report_scaling.py) 和 [基准](BENCHMARKS.md)。

## 06　CLI 与 MCP 共享查询逻辑

查询正确性集中在 Store、Query、Reports，接口层负责参数校验、预算和展示。CLI 和 MCP 参数命名有所区别，如 `--group-by` 与 `group_by`。新增选项需核实两端默认行为、错误消息、中英文帮助和迁移方式。MCP 通过 stdio 传输，不能向协议 stdout 混入普通日志。见 [帮助测试](../tests/test_help_format.py) 和 [MCP 测试](../tests/test_mcp.py)。

## 07　诊断附加证据与循环边界用显式字段

提取版本 13 把 libclang 诊断的 ranges、children/notes、fix-its、category、option 放入 `diagnostics.extras` JSON。修复信息只展示、不应用。首次汇总用 `NOT INDEXED` 避开索引回表，并在新连接设置 `temp_store=MEMORY`；这是速度换内存，实测峰值 290.5 → 1299.7 MB，详见 [验证记录](VALIDATION-0.5.1.md)。循环/switch 后无法确定到达写时保留边界标记而不是静默显示确定的来源。简单、唯一的局部指针副本（`int *q=p`、`q=p`）传播到原 pointee；分支、多候选与字段实例不传播，仍按未知处理。

## 08　工具链诊断与项目诊断分开

提取版本 24 在系统头位置标记或明确的未知/未声明 `__builtin_*` 内建诊断之外，还要求未声明的 `__*` 标识符有同名宏展开的 note（例如 CMSIS 的 `__DMB` 展开为 `__dmb`）才归为工具链问题。普通双下划线标识符和诊断中任意出现的内建名称不足以降级项目错误。libclang 解析固定追加 `-ferror-limit=0`，避免 20 条工具链错误截断后面的项目代码。工具链诊断保留原始 severity、位置和 extras，但不计入 TU 的 `errors`，因此只含工具链诊断的 TU 为 success。`status` 单独给出工具链诊断数量/TU 数及 `--origin toolchain` 提示；`diagnostics` 默认只显示 project，`--origin toolchain|all` 展开，`--group-by origin` 汇总。隐藏数量沿用同一组筛选条件。见 [工具链诊断测试](../tests/test_toolchain_diagnostics.py)。

## 08　MCP 配置与项目绑定分离

安装配置只描述如何启动 stdio server，不写项目 DB 路径。会话通过 initialize 的 workspace root、MCP roots/list、cwd 或每次调用的可选 projectPath 选择项目；多个项目按根缓存独立 Query。这样 Claude/Codex/DSH 的全局配置可以共享而不互相覆盖。显式 --db 只用于手动固定。参考 @colbymchenry/codegraph 1.6.7 的 roots/list + projectPath 设计。见 [MCP/agent 测试](../tests/test_mcp.py) 和 [USAGE](USAGE.md)。

## 09　变更差异与影响候选之间加确定性适配层

CodeDiff 是独立 wheel，只负责比较和输出 schema v1 JSON。`cppgraph change-impact` 把 `changed_ranges.new` 映射到命中的最内层符号，再复用 Store/Query 的 family+bfs 得到 calls/registers/overrides 反向候选和 include 依赖。Skill 只负责流程、业务规则与最终解释；不能让 Agent 自己从 diff 文本猜行号到符号的映射。无法映射、未索引和删除项必须出现在 warnings/coverage_note 中。删除项旧索引支持先不在 v0.1 范围内。见 [change-impact 测试](../tests/test_change_impact.py)。


## 索引版本与间接调用边界

函数指针目标传播准确率不足，容易让 AI 将猜测的边当作修改影响。移除 `callable_flow` 及其存储，保留注册、未解析间接调用与引用证据。空结果不能排除运行时调用。

SQLite 是专用缓存，不支持跨提取版本读写或数据迁移。版本缺失或不一致时查询报错，运行 `cppgraph index` 在事务内重建。命名目标需再次指定 `--target`、`--compile-db` 和原先的筛选、编码及可信驱动参数。提取版本与软件发布版本独立。历史验证记录仅适用于各自快照。
