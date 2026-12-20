# feat/references 全量验证（2026-12-20）

## 优化后结论

初版引用存储按 TU 重复，造成严重体积和耗时回退。改为**每个引用位置一行**（owners 记录 TU）后复测：

| 指标 | 0.5.3 源码基线 | 初版 | 优化后 |
|---|---:|---:|---:|
| 全流程 | 572.71 s | 2,141.27 s | **734.83 s** |
| 数据库 | 5,591,523,328 B | 21,547,741,184 B | **6,101,487,616 B** |
| symbol_refs 行数 | — | 16,685,672 | **1,110,932** |
| insert_references | — | 1,081.9 s | **22.7 s** |

- 对初版：时间 **−65.7%**，数据库 **−71.7%**。
- 对 0.5.3 源码基线：时间仍 **+28.3%**（+162.1 s），数据库 **+9.1%**（+510 MB）。
- 数据未丢：symbol_refs 去重为 1,110,932 个 site；owners 展开后共 **16,685,672** 个 owner 项，等于初版原始引用行数。单 site 最多由 724 个 TU 共享。
- 结果一致：742 个 TU 逐 TU 的 state/nodes/edges/includes/unresolved/diagnostics 与基线 742/742 一致；25/25 既有查询正常。

### 优化措施

- symbol_refs 主键改为 (target,file,line,col) WITHOUT ROWID，一行一个引用位置；owners 为逗号分隔的 translation_units.id，不再为每个 TU 重复 target 字符串、路径和一行记录。
- insert_references 在内存中以整数 bitmask 合并同一 site 的 owner；在写入循环结束后 flush_references() 一次 upsert。每个 site 只写一行。
- delete_tu 不立即删整行，只记下被删除 TU 的 id；flush 时一次扫描把该 id 从 owners 中移除，为空才删 site。增量/新 TU 通过 ON CONFLICT 合并 owner。
- 删除了 ix_ref_target、ix_ref_tu，主键本身承担按 target/file/line/col 的查询和排序；symbol_refs_count 由 GROUP BY 改成直接 count，symbol_refs_for 直接按主键顺序取页。
- EXTRACTION_VERSION 16 → 18（17 为声明 records，18 为去重引用存储）；旧引用表可丢弃，版本变化会触发重建。
- 配套测试：snapshot 把 owners 转成 TU path 比较（避免仅因 id 重编号而误报）；新增跨 TU 共享 site / 部分 owner 删除测试。全量 **179 passed in 47.72 s**。

### 仍存在的差距

剩余 +162.1 s 几乎全部在 streaming 阶段（630.3 s vs 457.7 s）；建索引、合并、汇总、commit 已基本回到基线（30.2/6.1/13.5/53.7 s）。worker 累计耗时 3,382.8 → 4,431.5 s（+31.0%），来自新增引用/声明记录在解析提取侧的成本（16.7M 次引用、node_records），不是 SQLite 存储。要继续追到基线，需要压缩 worker 结果表示或缩减引用采集成本；本轮从 insert_references 角度已消除 1,059 s 的写库成本。

## 条件

- OpenCV 5.x（7c255ac），build-msvc/compile_commands.json；MSVC vcvars64.bat
- mode=standard、jobs=8、force=True、timeout=0；新建空数据库。
- 基线：build/timing-0.5.2-1797705247162/result-full-j8-optimized.json（0.5.3 优化后源码；572.71 s，5,591,523,328 B）。
- 初版：build/timing-references-1797721011459/result-full-j8-references.json。
- 优化后：build/timing-references-dedup-1797724376638/result-full-j8-references-dedup.json，数据库 full-j8-references-dedup.db（6.10 GB）。
- 同一测量脚本（包装 IndexProgress.stage、Store 方法和 indexer.stream，time.perf_counter() 计全程）。

## 优化后的数据

- 742 TU；676 success / 66 partial / 0 failed / 7 missing；nodes 68,478；edges 1,897,328；includes 48,036；unresolved_calls 2,539,335；diagnostics 68；callable_flows 397,351；callable_owners 4,256,293；node_variants 82,254；node_owners 5,422,918；ref_targets 250,821。
- symbol_refs 1,110,932（site）；owners 展开 16,685,672；PRAGMA quick_check ok，foreign_key_check 0，freelist 0。
- 25/25 旧查询返回；新工具 references/declarations/type-definition/type-hierarchy/ast 全部正常。
  - references cv::Mat（10,208 site）limit 10 + summary 从 2.25 s 降到 0.004 s。
  - type-definition cv::Mat::u → UMatData @ mat.hpp:705:19（约 3.8 s）；type-hierarchy cv::_InputOutputArray → _OutputArray → _InputArray；ast cv::Mat::deallocate 正常。

## 初版的问题（已修复）

初版 symbol_refs 为每个 (target,file,line,col,tu) 一行：16,685,672 行，按 site 去重只有 1,110,932 个位置，跨 TU 重复 15.02 倍（cv::Mat 396,315 行 vs 10,208 site）。insert_references 1,081.9 s（总时长 50.5%），建索引 +209.2 s，commit +176.3 s，数据库 21.55 GB。

| 阶段/指标 | 0.5.3 基线 | 初版 | 优化后 |
|---|---:|---:|---:|
| Streaming | 457.7 s | 1,608.5 s | 630.3 s |
| Building SQLite indexes | 33.9 s | 243.2 s | 30.2 s |
| Merging | 5.8 s | 26.2 s | 6.1 s |
| Aggregating | 14.3 s | 23.7 s | 13.5 s |
| after commit | 60.2 s | 236.4 s | 53.7 s |

初版只作为问题复现的中间记录保留在 build/timing-references-1797721011459/。
