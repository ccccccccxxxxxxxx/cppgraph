# cppgraph 查询可靠性与基准

> 历史快照，基于 0.4.1 测试库，记录引入命名目标和原生重写关系前的查询优化。当前行为与后续测量见 [0.5.0 说明](BUILD-TARGETS.md) 和 [基准索引](BENCHMARKS.md)。

## 使用与迁移

沿用原项目、编译数据库、排除项和模式执行一次 `cppgraph index`，生成汇总并更新配置元数据。正常增量更新只重算受影响的调用点文件。写库与汇总在同一 SQLite 事务内完成。旧版只读库仍能查询，未建汇总时要从原始记录聚合，首次查询可能很慢。避免新旧写入程序交替更新同一库，旧写入程序不了解汇总表。切换回旧程序写库后，请用新程序在单独路径重建。

| 需求 | CLI 示例 | MCP 参数 |
|---|---|---|
| 合并相同证据，保留变体 | `cppgraph unresolved --limit 10` | 默认 `group_by=evidence` |
| 逐条核实 TU 来源 | `cppgraph unresolved --group-by none --detail full --file common.h` | `group_by=none, detail=full` |
| 同位置总次数与不同 TU 数 | `cppgraph unresolved --group-by location` | `group_by=location` |
| 定位间接调用 | `cppgraph unresolved --reason function_pointer --cursor 0` | `reason=function_pointer, cursor=0` |
| 诊断分类与原文 | `cppgraph diagnostics --group-by cause`，再用 `--group-by none` | `group_by=cause` 或 `none` |
| 选择重载 | `cppgraph show "ns::pick(int)"`，或把候选中完整的 `id:…` 传给 callers、impact、path 等 | 在 symbol 或路径端点传相同字符串 |

默认列表从逐 TU 改为逐证据。匹配计数始终以原始行为单位。证据键含文件、行、列、类别、原因、调用者 ID、引用名、声明位置、追踪根和详情。合并行展示的 TU 只是样例，其他 TU 仍在原表。按位置统计单独计算不同 TU 数，同一 TU 的变体不可重复相加。分页游标按展示项计数，修改筛选、分组或索引后从头开始。需要原来列表行为的客户端显式传 none。仍采用 OFFSET，极深分页和大范围组合筛选可能较慢。

重载优先读精确名称索引。指定签名后不再去掉参数回退到同名符号。签名使用索引中的名称和参数拼写，不做 typedef 等价推导。显示签名无法区分 const 等变体时使用 ID。通常取 Clang USR，无 USR 时使用路径与位置等信息，跨版本、改名、移动后应重新确认。候选至多展示 50 项，还受字符预算限制。

`status` 显示源文件覆盖率、完整解析率、编译驱动、目标、标准、宏配置集合数、系统头目录数及配置警告。宏摘要只针对显式 -D/-U。用 `doctor --sample <源文件> --compile-db <数据库>` 核对归一化后的输入和实际解析到的头文件样例。显式 target 优先于驱动前缀，显式 sysroot 避免混入推测的工具链目录。保留影响预定义宏的优化等级。未执行编译数据库中的编译器，也未注入宏来绕过错误。系统头推导仍可能与 GCC 的内建目录、版本和 multilib 不同。同文件多套配置继续取第一套并告警，需要分目标建立独立索引。首次缺失的生成头在源码目录或显式搜索目录出现后可触发重解析。复杂 include 搜索或外部环境改变后应核实诊断并按需强制重建。

## 数据与方法

Windows 11 build 26300，Python 3.15.2，SQLite 3.53.4，libclang 18.1.1。基线使用任务开始时的工作区源码快照，含既有未提交修改。读取了 cppgraph-opencv-0.4.1-report.md 和配套数据库，使用独立数据库副本，未改写原库。OpenCV 版本按报告为 7c255ac05dcf30a2ede420326bf67a0710614802。standard 模式，build-msvc 的 749 个选中输入均为 cl.exe、C++17、默认目标，742 个现存输入的规范化参数摘要与数据库一致，另 7 个文件缺失。CMakeCache 中 WITH_OPENCL=OFF。

按报告配套的 26 条参数顺序，在同一进程内对每轮打开一个 Query，计时 MCP tools/call 处理函数，不含网络和进程启动。基线 1 轮，优化后 3 轮取中位数，未清理操作系统缓存。绝对延迟受缓存影响，不能据此推算其他机器或端到端索引速度。26 个请求均正常返回，涉及 16 个工具，其中 dataflow 返回未索引提示。响应成功不能证明分析准确。

| 请求 | 优化前 ms | 优化后中位 ms | 核对 |
|---|---:|---:|---|
| OC13 affected | 14751.51 | 39.57 | 724 个 TU，见下文 |
| OC15 默认前 10 项 | 12981.23 | 57.49 | 总数未变，首屏由 2 个位置变为 10 个 |
| OC16 function_pointer 前 5 项 | 7474.66 | 13.47 | 512 条原始记录，493 组证据 |
| OC17 按 reason | 16047.95 | 130.53 | 8 组，输出与原文哈希一致 |
| OC18 按 location 前 10 项 | 17105.95 | 53.52 | 65984 个位置，输出与原文哈希一致 |

[全部计时](query-timings.csv) · [回放输入](query-cases.jsonl)

原 SQL 在大量原始行上连接符号和排序，EXPLAIN 显示 SCAN 与临时排序 B 树。原因筛选使用表达式，分组同时为总数和当前页重复执行。现在默认页用 ix_facts_site，位置页用 ix_locations_page，原因筛选用 ix_facts_reason，展示时仅对页内调用者查名字。常用聚合读取证据权重，复杂过滤的位置统计回到原表计算精确 TU 数。对副本首次建立索引与汇总耗时约 24.56 秒，文件从 5,450,436,608 增至 6,230,687,744 字节，增加 744.1 MiB。该值不含完整项目重解析，也不代表增量更新成本。

## 正确性核验

- 原始 2,539,335 条，两份汇总的 hits 求和均一致。共 102,380 组证据，65,984 个位置。external 2,512,930、builtin 10,699、unknown 12,686、indirect 516、ambiguous 2,504。external 表示索引范围外的声明。unknown、编译诊断和缺头不能按数量直接归因。
- 676 success、66 partial、0 failed。按选中输入计算覆盖率 742/749，完整解析率 676/749。62 个 TU 报生成头缺失，4 个 TU 报常量表达式错误，另有 2 条警告。分类按诊断文本启发式判断，原始严重度与消息保留。关闭构建选项和缺头同时出现，未做切换选项的因果实验。
- 抽取 arithm.cpp、loadsave.cpp、onnx_graph_simplifier.cpp，分别复现缺头、成功、常量表达式错误。调用等边按 src/dst/kind/file/line 去重，包含按 src_file/dst_file/line 去重，unresolved 按 src/file/line/col/ref_name/category/reason 比多重集。三组均与旧库无增删，边数依次 2847、1793、3463，包含数 58、67、65，unresolved 数 4164、824、3224。此检查不覆盖所有字段。
- cv::imread 两个候选通过完整签名与 ID 分别命中 loadsave.cpp 的 763、794 行，与源码一致。OC08 路径逐跳核对了 color.cpp 第 328 行赋值、matrix.cpp 第 1223 行 release 和第 1165 行 deallocate。最后一跳有条件，直接边也不保证运行时一定执行。
- core.hpp 的 724 个 TU 与原始 includes 的 DISTINCT tu 一致，均有包含路径。旧实现跨 TU 拼接并对每个上游文件重复递归，新实现按同一个 TU 反向遍历，依赖文件从 891 变为 786。独立递归 SQL 按 dst_file 和 tu 同时连接，所得 786 个文件集合完全一致。这验证了索引内一致性，未与完整构建依赖清单比较。
- 真实 CMake 4.4.0、Ninja 1.13.2、Arm GNU 14.3.1 构建独立 C 和 C++ 静态库。C 样例验证 stdint、构建宏和直接调用，C++ 样例验证重载选择。另有多 TU、同位置多证据、条件包含、缺失生成头恢复、失效旧证据、虚派发和函数指针回归。

## 复现

在两个可信源码目录和同一原始索引的两个独立快照上进行。快照请在无写入且 WAL 已合并时复制，或使用 SQLite backup。以下命令在更新后的项目根目录运行。仅为复现查询，第二步只更新副本的汇总，正常使用请走 index。

```powershell
python scripts/benchmark_queries.py before.db docs/query-cases.jsonl --source PATH_TO_OLD_CHECKOUT
python -c "from cppgraph.store import Store; s=Store('after.db',create=True); s.begin(); s.refresh_call_reports(rebuild=True); s.commit(); s.close()"
python scripts/benchmark_queries.py after.db docs/query-cases.jsonl --repeat 3
python -m pytest -q --tb=short --basetemp="build/gcc-tests-$([guid]::NewGuid())"
git diff --check
```

测试时把上述 CMake、Ninja 和 arm-none-eabi-gcc/g++ 的 bin 加入当前进程 PATH。全量 162 项通过，耗时 43.85 秒，未跳过。缺工具时真实构建测试会跳过。

## 边界与下一步

- 调用与影响分析基于静态图，给出代表性位置。虚方法族使用 libclang 的重写关系，实际分派仍不确定。注册不能证明发生调用，间接调用点不推断目标。宏分支、模板实例、缺失 TU、过滤的外部头、深度与输出预算都会导致漏报。失败 TU 可能沿用旧图。空结果不能证明没有影响。
- 本轮没有重新全量构建或解析 OpenCV、测量索引峰值、切换 OpenCL、执行完整项目测试集或建立全图真值，未测 GCC 版 OpenCV、其他操作系统及百万级深分页。报告中的 834 秒与 1,689 MiB 未复测。
- 优先补齐按目标配置和实际编译依赖的对照，再验证虚调用、模板和间接调用的召回率与误报率。性能方面应测高扇出共享头增量刷新代价、汇总空间和深分页，再决定是否引入路径字典或键集分页。
