# 回归和基准索引

[交接入口](HANDOFF.md) · [开发指南](DEVELOPMENT.md) · [待验证项](ROADMAP.md)

先选择要验证的问题。索引速度、单次查询延迟、关系准确性和协议可用性各自需要不同证据。下表是历史记录，未经本次文档整理重新测量。

| 问题 | 可查证的基线 | 比较限制 |
|---|---|---|
| 重载、模板和 unknown 如何分类 | [0.3.3 fmt 报告](CPP-P0-FMT-0.3.3.md) | 32 个 TU，使用经调整的 MSVC 编译库 |
| 流式写入、内存及完整重建 | [0.4.0 大型工程对比](SCALE-0.4.0.md) | OpenCV 369 TU 与后续 742 TU 不同。生成头文件、模式、编译配置都影响结果 |
| unresolved 为什么慢、如何核对原始计数 | [0.4.1 数据集查询报告](QUERY-RELIABILITY.md)、[26 个输入](query-cases.jsonl)、[计时 CSV](query-timings.csv) | 数据库副本、旧版本快照，CSV 对应该报告，不能标作 0.5.0 结果 |
| 独立目标、真实 GCC、原生重写关系、深分页 | [0.5.0 验证](BUILD-TARGETS.md) | 新查询与汇总在既有库副本上测试，未完成新版大型工程全量重建 |
| 交付物 | [开发指南](DEVELOPMENT.md) | 0.5.0 Windows x64 内置 libclang 18.1.1，历史安装包 SHA256 为 `14b2f1f9dec310878db828af40971c76243097cec714e369c1bfdc05b334ecd4` |

## 快速复测

```powershell
python -m pytest -q -rs tests/test_call_accuracy.py tests/test_reliability.py tests/test_report_scaling.py
python scripts/benchmark_queries.py --help
```

[回放脚本](../scripts/benchmark_queries.py) 接收 SQLite 索引和 JSONL。每行需有 `id`、`tool`，`args` 为参数对象。它在进程内调用 MCP 处理函数，逐条输出响应耗时、字符数、错误标记和文本 SHA256。`--source` 会导入该目录下的 Python 模块，仅指定可信源码目录。脚本不负责建库。

以下示例从新源码目录运行。预先准备可独立读取的两份索引及旧版源码路径，设置环境变量。示例用例包含 OpenCV 专用查询，其他项目请换成自己的 JSONL。

```powershell
$cases = "docs/query-cases.jsonl"
$results = New-Item -ItemType Directory -Force -Path "build/bench-$([guid]::NewGuid())"
python scripts/benchmark_queries.py $env:OLD_DB $cases --source $env:OLD_SOURCE --repeat 3 |
    Set-Content -Encoding utf8 (Join-Path $results.FullName "before.jsonl")
if ($LASTEXITCODE) { throw "Baseline replay failed" }
python scripts/benchmark_queries.py $env:NEW_DB $cases --repeat 3 |
    Set-Content -Encoding utf8 (Join-Path $results.FullName "after.jsonl")
if ($LASTEXITCODE) { throw "Candidate replay failed" }
```

- **只改查询**时使用相同原始记录的数据库快照。写入停止后通过 SQLite backup 创建一致副本，避免只复制活动 WAL 库的主文件。使用独立目录，原始项目和基线保持只读。若新方案需额外汇总，单列建表成本。
- **改提取或编译参数**时用两套源码分别从零建库，明确相同的源码提交、目标、编译数据库、模式、排除项、额外源、生成头、环境和并发。记录选中、成功、partial、failed、缺失 TU 及诊断原因分布。再做无变化、单 TU、共享头和删除场景。增量结果与相同输入的新全量库交叉验证。
- **判定精度**时按关系集合计算 TP、FP、FN。精确率为 TP / (TP + FP)，召回率为 TP / (TP + FN)。分母为零时标为不适用。分别验证静态直接调用、虚方法候选、注册和间接调用点。确认出错、未索引、找不到和预算截断未被计为正确的空结果。
- **判定性能**时记录机器、Python、SQLite、libclang、编译器版本、模式、样本量、缓存状态、重复次数。首轮与稳态分别列出。采集主进程和工作进程内存、主库与临时文件大小、解析和写入时间。没有测量的指标明确留空。页面文本不同要检查语义差异，不能仅比耗时。

## 写入验证结果的最小模板

```text
日期、基线和变更版本、是否含未提交修改
数据集和源码提交、编译参数来源、目标、模式、工具版本
复现命令与工作目录、重复次数、缓存和计时口径
TU 覆盖、诊断分布、原始及去重数量、证据抽查、TP / FP / FN
耗时、峰值、库大小、增量和迁移代价、退化项
跳过及受阻项、可得结论、仍需验证的边界
```

## 2026-12-19 未发布工作区：OpenCV 旧库的 call report 汇总

在独立副本上重算既有 742 TU、2,539,335 条 unresolved 记录的 0.5.0 后工作区：首次汇总 36.762 s → 11.754 s；进程峰值 Working Set 290.5 → 1299.7 MB。uc_facts 102,380、uc_locations 65,984、uc_seek 1,455 与分类计数不变。只重算汇总，没有重新解析工程。单 TU 删除后汇总 5 次复测中位数 1.419 s（1.308–1.470）；早先冷缓存单次 1.949 s 未复现。未采用额外 file 索引（+355 MB）。完整条件、复测变体和受阻项见 [验证记录](VALIDATION-0.5.1.md)。

## 2026-12-20 OpenCV 5.x 全量重建（MSVC standard）

源码提交 `7c255ac`。MSVC vcvars64 环境、`build-msvc/compile_commands.json`（1,019 条、选中 749 个源文件）、`--mode standard --jobs 8 --memory-limit 8G --timeout 0`，独立新库：**742 TU，676 success、66 partial、0 failed、7 missing；754.28 s，采样峰值 1,721 MiB，主库 5,582,553,088 B**。相比 extraction 11 旧库：calls/inherits/includes/unresolved/diagnostics/状态一致；nodes 68,457→68,478、registers 209,565→209,620、新增 overrides 11,078（边差 11,133 = 11,078 + 55）。26 个既有查询重放 26/26、isError=0；SQLite quick_check=ok、外键 0。细节见 [验证记录](VALIDATION-0.5.1.md)。


## 提取版本 23 的变更符号映射微基准

Windows、Python 3.15.2、SQLite 3.53.4。取 `27128d5` 的 `_match_symbols` 与当前批量实现，使用同一个只读测试阶段的内存数据库。生成 100 个源文件，每个文件 50 个单行函数，每个函数在对应头文件有一条变体。查询前 30 个头文件的第 1–50 行。预热一次，交替执行 5 轮，按 ID、文件、变更行、最内层标记排序核对，1,500 条一致。中位耗时从 78.19 ms 降至 11.94 ms。仅计符号读取和匹配，未测真实工程端到端耗时或峰值内存。回归用例见 [批量查询测试](../tests/test_change_impact.py)。
