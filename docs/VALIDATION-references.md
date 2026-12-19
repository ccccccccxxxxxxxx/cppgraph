# feat/references 全量验证（2026-12-20）

## 结论

新功能本身在 OpenCV 数据库上正常，索引数据也与 0.5.3 一致；但全量索引的**时长和数据库体积严重回退**，当前不适合直接发布：

- 全流程 **572.71 s → 2,141.27 s**（+273.9%，3.74 倍）；
- 数据库 **5,591,523,328 → 21,547,741,184 字节**（+15,956,217,856，+285.4%，3.85 倍）；
- 主因是 `symbol_refs`：**16,685,672 行**，按 target+file+line+col 去重后只有 **1,110,932** 个位置（15.02 倍跨 TU 重复）；`Store.insert_references` 单独耗时 **1,081.9 s**，占总时长 50.5%。

## 条件

- 源码提交：`feat/references` @ `ccd4b82`
- OpenCV 5.x（`7c255ac`），`build-msvc/compile_commands.json`
- MSVC `vcvars64.bat`；`mode=standard`、`jobs=8`、`force=True`、`timeout=0`；新建空数据库。
- 测量脚本与 0.5.3 源码基线相同：包装 `IndexProgress.stage`、`Store` 方法和 `indexer.stream`，用 `time.perf_counter()` 计全程（含读编译库、解析、提取、写库、汇总、commit）。
- 基线：`build/timing-0.5.2-1797705247162/result-full-j8-optimized.json`（0.5.3 优化后源码，572.71 s，5,591,523,328 字节）。
- 本次：`build/timing-references-1797721011459/result-full-j8-references.json`；数据库 `full-j8-references.db`（21.55 GB）。
- 对照发布 wheel 0.5.3 的 502.31 s 也是明显回退，但本次以同一测量脚本的源码基线为主。

## 结果一致性

- 742 个实际索引 TU；676 successful、66 partial、0 failed、7 missing（与基线一致）。
- 逐 TU 的 state/nodes/edges/includes/unresolved/diagnostics **全部按路径比较一致**（742/742 无差异）。
- 表计数一致：nodes 68,478；edges 1,897,328；includes 48,036；unresolved_calls 2,539,335；diagnostics 68；callable_flows 397,351；callable_owners 4,256,293。
- 新增数据：symbol_refs 16,685,672；ref_targets 250,821；node_variants 74,872 → 82,254；node_owners 4,690,571 → 5,422,918。
- `PRAGMA quick_check` = ok；freelist_count = 0。

## 时间分段（秒）

| 阶段 | 0.5.3 源码基线 | 新索引 | 变化 |
|---|---:|---:|---:|
| Streaming standard index into SQLite | 457.7 | 1,608.5 | +251.4% |
| Building SQLite indexes | 33.9 | 243.2 | +616.9% |
| Merging symbols and cleaning stale records | 5.8 | 26.2 | +349.6% |
| Aggregating unresolved call evidence | 14.3 | 23.7 | +65.7% |
| Collecting index statistics | 0.4 | 2.9 | +694.3% |
| commit 标记到结束 | 60.2 | 236.4 | +292.5% |
| **全程** | **572.71** | **2,141.27** | **+273.9%** |

Store 方法耗时（秒）：`insert_references` 1,081.9（新）；`commit` 59.8 → 236.1；`add_unit_nodes` 25.7 → 153.4；`insert_edges` 33.3 → 126.3；`add_callables` 27.8 → 78.0；`gc` 5.8 → 26.2。worker 累计耗时 3,382.8 → 4,449.5 s（+31.5%），最慢单 TU 22.8 → 32.7 s。

## 数据库体积

| | 0.5.3 源码基线 | 新索引 |
|---|---:|---:|
| 字节 | 5,591,523,328 | 21,547,741,184 |
| GiB | 5.21 | 20.07 |
| page_count × 4096 | 1,365,118 × 4096 | 5,260,679 × 4096 |

## 功能正常性

- 旧 `docs/query-cases.jsonl` 的 25 个仍存在的查询（排除已移除的 dataflow）**25/25 返回，无异常**；mean 0.051 s，max 0.248 s。
- 新工具通过 MCP `call_tool` 与 CLI 子进程各验证：
  - `references cv::Mat::deallocate` → 1 个引用；`references cv::Mat`（396,315 raw rows / 10,208 distinct sites）limit 10 + summary 用时 2.25 s；
  - `declarations cv::Mat::deallocate` → mat.hpp:1941:10 声明 + matrix.cpp:1335:11 定义；
  - `type-definition cv::Mat::u` → `UMatData *` → `UMatData` @ mat.hpp:705:19（libclang 临时解析约 3.5–4.0 s）；
  - `type-hierarchy cv::_InputOutputArray` → `_OutputArray` → `_InputArray`；
  - `ast cv::Mat::deallocate` → CXX_METHOD / TYPE_REF / COMPOUND_STMT 等（约 3.4 s）；
  - `status` 正常；CLI 以上命令 rc=0，MCP 均返回文本。
- 未发现节点/边/未解析/诊断计数因 references 索引而变化。

## 风险与下一步

`symbol_refs` 为每个引用位置保留每个 TU 的一行（`UNIQUE(target,file,line,col,tu)`），而头文件引用被每个包含它的 TU 重复；再加索引后造成 15× 重复和 16.7M 行的写入/建索引开销。建议在发布前先做去重存储（site 唯一 + site↔TU 映射/计数）或等价压缩，并重新做 OpenCV 全量测量。当前版本适合正确性验证，不适合作为大项目默认索引。
