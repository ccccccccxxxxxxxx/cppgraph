# cppgraph 0.5.1 验证记录（提取版本 13）

[交接入口](HANDOFF.md) · [基准索引](BENCHMARKS.md) · [路线图](ROADMAP.md)

这是未发布的工作区记录，不代表已发布版本。日期：2026-12-19。

## 已验证

- 把 STM32Cube bundles 中的 CMake 4.4.0、Ninja 1.13.2、Arm GNU 14.3.1 的 bin 目录加入当前进程 PATH 后，全量 `python -m pytest -q --tb=short -rs`：**173 passed, 0 skipped, 42.62 s**。其中 `tests/test_gcc_build.py` 的 C 和 C++ 两项真实构建通过：CMake 生成、Ninja 构建、索引 1 个成功 TU、`q.status()` 含 arm-none-eabi、`[direct]` 路径和 GCC 探测均断言通过。未设置 PATH 时全量 170 passed、2 skipped；改动前基线 164 passed、2 skipped。最初 4 个 subprocess 测试因宿主 STDIN 句柄无效在捕获模式下报 WinError 6，测试为 `subprocess.run` 显式传 `stdin=subprocess.DEVNULL` 后通过。
- `tests/test_call_accuracy.py` 新增多重继承、虚析构、同名非虚方法、跨 TU 回调/别名/表、条件表达式候选、反例、模板特化；直接关系和推断候选分开核对。条件表达式 `b ? one : two` 现在会为两个候选都生成 `registered` 边，`foo(bar())` 不生成注册边。
- `tests/test_dataflow.py` 验证循环后的读取不再被当作确定的 reaching write，而显示 `after loop/switch boundary; reaching writes unknown`；循环后的确定赋值会清除该标记。还新增 `int *q=p` 和 `q=p` 后 `*q` 写入的指针副本别名 case，写入会到达目标 `x`，重新绑定前指向的 `y` 不混入。
- `tests/test_incremental.py` 扩展增量与从零全量对比：包含 diagnostics、translation_units 状态、files、callable_flows、uc_facts、uc_locations、uc_seek；新增“增文件 → 共享头变化 → 删文件”的连续差分。`missing_headers` 因文档已有的首次缺头差异不参与比较。
- `tests/test_reports.py` 验证 `detail=full, group_by=none` 显示 libclang 的 category、option、ranges、notes 和 fix-its；默认分组输出不变。删除 `extras` 列模拟旧库时仍可只读查询；下一次可写打开迁移该列。
- 提取版本从 12 升到 13；旧索引会在下一次 index 时按已有规则全量重建。新增的 `diagnostics.extras` 是带默认值的可空追加列，读查询对旧库做了列存在性保护。

## 首次汇总性能（OpenCV 旧数据库副本）

只重算已有 OpenCV 742 TU、2,539,335 条 unresolved 记录的数据库副本的 call report；**没有重新解析项目，也没有核对构建输入**。数据集为 extraction_version 11、standard 模式的旧库。所有写入都在复制后的独立文件上，原始库未改。

| 路径 | refresh_call_reports 时间 | 进程峰值 Working Set |
|---|---:|---:|
| 优化前 Store.refresh_call_reports | 36.762 s | 未在该次采样 |
| 旧聚合路径复测（index 计划 + temp_store=FILE） | 42.733 s | 290.5 MB |
| 仅 NOT INDEXED、temp_store=FILE | 15.744 s | 290.5 MB |
| 采用：NOT INDEXED + temp_store=MEMORY | **11.754 s** | **1299.7 MB** |

结果核对：uc_facts 102,380、uc_locations 65,984、uc_seek 1,455，category 计数为 external 2,512,930、builtin 10,699、unknown 12,686、indirect 516、ambiguous 2,504，与基线一致。以上为单次计时，未做多轮中位数或清缓存控制；绝对时间受主机负载和磁盘缓存影响。目标是从 0.5.0 报告的 39.39 s 回到 0.4.1 的 26.30 s 量级。

根因定位：全量 GROUP BY 采用 `ix_uc_page` 有序扫描时，为取宽字段要在索引顺序中逐行回表；改 `NOT INDEXED` 做顺序全表扫描。另将连接的 `temp_store` 设为 MEMORY，以减少两个 GROUP BY 临时 B 树写盘。`PRAGMA temp_store` 不能从事务内修改，因此在 Store 创建时设置；读连接不受影响。

## fmt 12.2.2 的 GCC 全量构建核对（2026-12-20）

使用 STM32Cube 的 CMake 4.4.0、Ninja 1.13.2、Arm GNU 14.3.1（`arm-none-eabi-gcc/g++`），对 fmt 12.2.2（源码提交 `1c82ecb`）在 out-of-tree 新构建目录重新 configure/build，再以新生成的 `compile_commands.json` 执行 `cppgraph index --mode standard --jobs 4 --gcc-driver arm-none-eabi-g++.exe`。

- CMake 生成 52 条编译命令、32 个不同源文件；5 个源文件被多个测试目标用不同配置编译（format.cc×2、os.cc×5、test-main.cc×6、gtest-extra.cc×6、util.cc×6），cppgraph 报告多条配置警告并沿用首套配置。索引选中 32 TU：29 success、3 partial、0 failed，选中缺失 0。
- 编译结果：`libfmt.a`、`libfmt-c.a` 构建成功；`arm-none-eabi-g++` 在新自由内核目标上编译 3 个测试 TU（format-test.cc、os-test.cc、scan-test.cc）失败，原因是 std::thread / std::mutex 不可用；其余 49 个对象文件产出，测试可执行文件链接失败。cppgraph 的 3 个 partial 与这 3 个编译器失败 TU 完全对应（9 条 error 诊断、0 条 missing header），没有隐藏诊断。
- cppgraph：16,460 节点、83,667 边（calls 72,701、registers 4,751、inherits 4,061、overrides 2,154）、57 文件、203 个 include 边、82,699 条 unresolved；clean parse 29/32（90.6%），source coverage 32/32，mode=standard。索引耗时 34.09 s，采样峰值 773 MiB，主库 264,097,792 B。SQLite `quick_check=ok`、外键检查 0。
- 依赖核对：对 29 个 success TU，将 Ninja `-t deps` 的项目内依赖集合与 cppgraph `includes` 中该 TU 的 src/dst 文件集合比较，29/29 完全一致，0 差异；3 个 partial 没有编译器 depfile。
- 该验证是 GCC + bare-metal Generic 配置，不是旧报告 MSVC 配置；仍没有建立跨编译器真值集。

## OpenCV 5.x 全量重建（2026-12-20）

在 MSVC `vcvars64` 环境下，用 OpenCV 5.x（源码提交 `7c255ac`）已有的 `build-msvc/compile_commands.json` 对当前 cppgraph 做独立数据库的从零标准索引：`--mode standard --jobs 8 --memory-limit 8G --timeout 0`。

- 编译库 1,019 条 / 976 个文件，当前筛选逻辑选中 **749** 个源文件、其中 7 个生成文件仍不存在，实际索引 **742 TU**。
- 结果：**676 success、66 partial、0 failed**；源覆盖率 742/749（99.1%），clean parse 676/749（90.3%）；诊断 4 error、62 fatal、2 warning，启发式分类 missing_header=62、constant_expression=4。7 个缺失 TU 均为 build-msvc 下未生成的 opencl_kernels_*.cpp，和旧库基线一致。
- 图：**68,478 节点、1,897,328 边**（calls 1,594,317、registers 209,620、inherits 82,313、overrides 11,078）、1,273 文件、48,036 include 边、2,539,335 条 unresolved（ambiguous 2,504、builtin 10,699、external 2,512,930、indirect 516、unknown 12,686）。
- 与 extraction 11 的旧 742 TU 库比较：calls、inherits、includes、unresolved 及分类、diagnostics、TU 状态和文件数一致；nodes +21、registers +55（209,565 → 209,620）、新增 overrides 11,078。边总数差 11,133 = 11,078 + 55，没有发现覆盖退化。
- 性能：索引 **754.28 s**，采样峰值 1,721 MiB，主库 **5,582,553,088 B**（旧库 5,450,436,608 B）。SQLite `quick_check=ok`、外键检查 0。
- 用 [query-cases.jsonl](query-cases.jsonl) 的 26 个既有 OpenCV 查询（15 个工具）对新库重放：**26/26 返回，isError=0**。
- 仍未全绿：66 partial 是编译器本身的 missing_header/constant_expression 诊断，未通过改宏或隐藏诊断“修复”；7 个生成源未生成，未补造。没有做 `--mode full` 的 OpenCV 变量数据流索引。

**未完成/未采用**：

- 单 TU 删除后汇总做了 5 次独立副本复测：总耗时中位数 **1.419 s**（范围 1.308–1.470），其中 delete_tu 0.150–0.225 s、refresh 1.004–1.125 s、commit 0.126–0.149 s。最初一次冷缓存 1.949 s 未能复现；该中位数低于 0.5.0 报告的 1.88 s 和 0.4.1 的 1.65 s（历史数字来自不同环境，仅作量级参照）。临时给 unresolved_calls(file) 加索引的实验可到 1.655 s（那一次），但建立索引 7.761 s、数据库增加约 355 MB，不采用。
- 已用 STM32Cube 的 CMake/Ninja/Arm GNU 完成上述 C/C++ 小工程真实构建和 fmt 12.2.2 GCC 全量核对（29 success、3 partial，29/29 个成功 TU 的 include 集与 Ninja depfile 一致）；OpenCV 742 TU 的 MSVC 全量重建也已完成，但仍有 66 partial、7 missing，且没有做 `--mode full` 的 OpenCV 数据流索引。
- 已支持单一路径的简单局部指针副本别名（嵌套副本与重新绑定）；多候选/分支别名、结构体数组、字段实例区分和深层跨函数控制流的数据流扩展未做；现有验证仍以已列真值样例和原有测试为限。
