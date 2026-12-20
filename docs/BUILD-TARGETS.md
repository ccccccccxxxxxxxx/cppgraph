# 0.5.0 多目标索引和验证记录

[开发交接](HANDOFF.md) · [基准索引](BENCHMARKS.md) · [开发与验证](DEVELOPMENT.md)

## 使用

构建目标名由使用者指定，与 CPU 架构三元组分开。默认索引路径和已有 CLI 用法保持不变。首次建立命名目标时必须提供编译数据库，可传目录或 JSON 文件。

```powershell
cppgraph index --target debug --compile-db build/debug
cppgraph index --target release --compile-db build/release
cppgraph index --target debug
cppgraph watch --target debug
cppgraph status --target debug
cppgraph callers run --target release
cppgraph impact run --target debug
python -m cppgraph.mcp_server --db .cppgraph/targets/graph-debug.db
```

每个目标使用 `.cppgraph/targets/graph-名称.db`，单独保存元数据、图和解析检查点。名称允许字母、数字、下划线、短横线和非首位的点。避免只用大小写区分 Windows 文件名。不同时传 --db 和 --target。`cppgraph mcp` 现在只负责注册/卸载；启动 stdio MCP 用 `python -m cppgraph.mcp_server --db <索引路径>`。项目查询工具也接受可选 `projectPath`。

如果编译数据库里同一个源文件有多个命令，可按 output 字段或命令中的 -o 路径筛选。路径按命令中的拼写匹配，反斜杠转为正斜杠。目标名本身不筛选编译命令。

```powershell
cppgraph index --target sensor --compile-db build --output-glob "*sensor.dir/*"
cppgraph index --target display --compile-db build --output-glob "*display.dir/*"
```

筛选无结果或同一命名目标的同一源文件仍存在多套不同参数时会报错。命名目标保存上次使用的编译数据库路径、输出筛选和源码编码。项目中的额外源文件集和默认排除项仍共享，额外文件的推测配置需要单独检查。未命名索引继续兼容原有的首套配置加警告行为。

## GCC 对齐

```powershell
cppgraph index --target board --compile-db build/board --gcc-driver "D:\toolchain\bin\arm-none-eabi-gcc.exe"
cppgraph status --target board
```

默认不执行编译数据库里的程序。--gcc-driver 仅接受可信的绝对路径，使用 -dumpmachine 获取目标，用 -E -v 在空输入上探测 C 或 C++ 系统头目录。只向探测进程传入限定的架构、sysroot 和标准头控制选项，按不同语言和这些选项缓存结果。目标冲突会报错。后续执行命名目标 index 或 watch 时须再次显式指定该可执行文件。MCP 查询不启动编译器。

显式宏和优化等级仍来自构建命令，不复制 GCC 全部内建宏。libclang 与 GCC 的扩展、内建宏和 ABI 仍可能不同。GCC 风格 C++ 命令默认启用模板体的即时解析，显式的延迟解析选项优先。版本 12 的提取器通过 libclang 读取直接重写关系，旧图可只读查询，下一次 index 将自动全量重建。旧图中按名称和继承推断的关系可能混入其他重载。静态重写关系不保证某次调用的运行时目标。

## 验证与代价

Windows 11 x64、Python 3.15.2、SQLite 3.53.4、libclang 18.1.1。CMake、Ninja、Arm GNU 14.3.1 工具目录加入当前进程 PATH。测试命令如下。

```powershell
python -m pytest -q --tb=short --basetemp="build/gcc-tests-$([guid]::NewGuid())"
python -m pytest -q tests/test_call_accuracy.py tests/test_report_scaling.py tests/test_gcc_build.py tests/test_build_targets.py
```

真实 C/C++ 静态库分别验证常规索引和显式工具链探测。另用同一 C 文件的两套宏配置验证目标互斥、增量复用、MCP 查询和 watch 参数。人工标注见 tests/test_call_accuracy.py。用本轮开始时的源码快照与新源码分别建立样例索引，按关系集合比较。

| 样例 | 原 TP / FP / FN | 新 TP / FP / FN |
|---|---|---|
| 同名虚方法的 int、double 和 const 版本 | 3 / 6 / 0 | 3 / 0 / 0 |
| 模板可调用参数 | 0 / 0 / 3 | 3 / 0 / 0 |
| C 函数指针传参 | 3 / 0 / 0 | 3 / 0 / 0 |

9 个正例的合计精确率从 6/12 变为 9/9，召回率从 6/9 变为 9/9。仅适用于这组标注样例。模板和指针的判定对象是候选关系，不能解释为运行时一定发生的调用。

## 索引和查询基准

沿用上一轮报告中的 OpenCV 原始数据库副本，2,539,335 条 unresolved。在两份独立副本上分别执行更新前后的 Store.refresh_call_reports()。只比较汇总和查询层，没有重新解析整个 OpenCV。以下时间不含复制数据库。五次同进程调用 Query.unresolved(limit=10, detail="summary", group_by=分组, cursor=位置) 的中位数，未清理系统缓存。四个页面的文本逐字节一致。

| 分组 | cursor | 原 ms | 新 ms |
|---|---:|---:|---:|
| evidence | 0 | 81.74 | 0.36 |
| evidence | 100000 | 90.85 | 20.92 |
| location | 65000 | 64.13 | 7.94 |
| none | 2500000 | 489.63 | 1.85 |

原库 5,450,436,608 字节，生成汇总后原方案 6,230,687,744 字节，新方案 5,567,508,480 字节。新增空间从 744.1 MiB 降至 111.6 MiB。复用已有分类索引，缓存统计，在原始记录中每隔约 1024 条按位置保存分页起点，再归并不同分类的有序记录。极大单一位置及带筛选的深分页仍可能慢。旧库删除冗余索引后释放的页面可供 SQLite 复用，文件不保证自动缩小。

首次汇总含提交与关闭单次耗时从 26.30 秒增加至 39.39 秒。移除 loadsave.cpp 对应 TU 并重新聚合、随后回滚，耗时从 1.65 秒增加至 1.88 秒。两次均剩下 2,538,511 条记录。性能收益主要来自避免重复工作，不覆盖真实删除和全量建立的每种情况。

在 120 个 TU 各包含 500 条相同头文件调用的模拟数据中，替换一个 TU、刷新统计并回滚，计时不含回滚。五次中位数在证据未变时从 92.23 降到 2.27 毫秒，新增一个源文件调用且公共头证据未变时从 92.36 降到 3.58 毫秒。完整行比较保留重复次数，变化的文件才重算。实际改变大范围公共头时仍需重算受影响证据。未测本版完整 OpenCV 重建时间和峰值内存。
