# cppgraph 后续工作

[交接入口](HANDOFF.md) · [决策](DECISIONS.md) · [验证方法](BENCHMARKS.md)

这里是截至 0.5.2 的候选优先级，供用户选择下一项工作。当前请求和实际缺陷优先。旧文档中的 `index --dataflow` 是早期设想，已由 `--mode basic|standard` 取代。`feat/references` 分支已移除 `full` 变量数据流功能（`cppgraph dataflow`），改为实现基于 AST 引用的 `cppgraph references`（Find All References）。

## 已有实现

| 已交付能力 | 证据 |
|---|---|
| 分层索引、内存预算、检查点恢复、进度日志、可选变量分析 | [大型工程记录](SCALE-0.4.0.md)、[模式与恢复测试](../tests/test_scaling.py) |
| 原始 TU 溯源、按证据去重、签名和 ID 选择、覆盖率与诊断 | [查询可靠性](QUERY-RELIABILITY.md)、[回归样例](../tests/test_reliability.py) |
| 命名构建目标、GCC 可选探测、原生虚方法重写、深分页和增量证据复用 | [0.5.0 记录](BUILD-TARGETS.md)、[准确性测试](../tests/test_call_accuracy.py) |

## 0.5.2（提取版本 14）

- 工具链诊断与项目诊断分开：`diagnostics.origin` 为 `project` / `toolchain`，工具链诊断只作警告、不计入 TU 状态；解析追加 `-ferror-limit=0`；`diagnostics` 默认只看 project，`--origin toolchain|all` 与 `--group-by origin` 展开。全量回归 177 passed；STM32F407_LED 重索引后 26 success、1573 nodes、722 edges、555 toolchain diagnostics in 22 TUs（节点/边数量不变）。详见 [0.5.2 验证](VALIDATION-0.5.2.md)。

## 0.5.1 工作区进展（提取版本 13）

- 已做：扩充多重继承、条件回调、模板特化的真值例；条件表达式全部回调注册；循环读标记未知；增量差分覆盖 diagnostics/callable flows/report 表；诊断 extras（ranges、notes、fix-its、category、option）；首次汇总改用 NOT INDEXED 与 MEMORY 临时存储，36.762 → 11.754 秒。详见 [验证记录](VALIDATION-0.5.1.md)。
- 已做：STM32Cube 的 CMake 4.4.0、Ninja 1.13.2、Arm GNU 14.3.1 下，`test_gcc_build.py` 两项通过；fmt 12.2.2 新构建目录的 GCC 全量核对完成（32 选中 TU：29 success、3 partial、0 failed，29/29 成功 TU 的项目内 include 集合与 Ninja depfile 一致；3 partial 是 bare-metal 缺 std::thread/mutex 的测试 TU，编译器同样失败）。另用 MSVC vcvars64 和 build-msvc 编译库完成 OpenCV 5.x（7c255ac）742 TU 全量重建：676 success、66 partial、0 failed、7 missing；26 个既有查询重放 0 error。
- 仍待：单 TU 删除已复测（5 次中位数 1.419 秒，最初冷缓存 1.949 秒未复现）；复杂别名（分支/多候选/字段实例）、结构体数组、深层控制流的数据流扩展；失败 TU 等真值补例。简单局部指针副本别名已完成。P0/P1 其余内容仍按下文。

## P0　验证大型真实构建的分析可靠性

1. **端到端重建并核对构建输入。** 优先选择可复现的 GCC C/C++ 工程，同源多目标包含宏冲突、生成头与不同工具链路径。条件允许时复测 fmt 和 OpenCV。分别核对编译命令、目标、预处理结果与真实依赖清单。验收时列出每个目标缺失或多出的 TU、包含关系、诊断、全量耗时、内存及数据库大小。缺少原始环境时明确限制。
2. **扩大调用与影响真值集。** 现有标注仅覆盖 9 条正例。增加多继承、同名非重写、跨 TU 回调表与别名、条件宏、模板特化、缺失或失败 TU。核对源码、调用方向、证据位置和不确定性标签。分别报告直接边与推断关系的误报、漏报，禁止靠隐藏诊断或跳过难例提升数字。

## P1　消除已测退化并扩大数据流验证

1. **首次汇总与真实删除成本。** 上次单轮汇总从 26.30 秒增至 39.39 秒，删除一个 TU 从 1.65 秒增至 1.88 秒。先在相同副本上重复测量，区分排序、磁盘和缓存影响。复测高扇出共享头真实变化、组合筛选深分页及极大单位置。验收时核对原始计数、变体、TU 数、游标边界、回滚和空间代价。
2. **控制流与到达定义（已停止）。** `feat/references` 已移除 `full` 数据流模式；保留 standard 下回调候选所需的 pointer-only flow。相关回归改为 [引用查询测试](../tests/test_references.py) 和 [间接调用测试](../tests/test_indirect.py)。

## 维护方式

每项完成后把可复验结果链接到已交付表。仍不确定的部分继续列为待验证项。若改变默认行为，补充 [设计决策](DECISIONS.md)、迁移说明及双语帮助。
