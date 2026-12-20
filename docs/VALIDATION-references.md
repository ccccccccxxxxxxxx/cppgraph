# feat/references 全量验证（2026-12-20）

## 最新：第六轮移除 callable_flow 候选分析（提取版本 22）

- 删除 cppgraph/callable_flow.py、extract 调用和 indexer 的 add_callables；删掉 callable_flows_by_id 表/视图、translation_units.flow_bits、Store.add_callables/callable_sources、Query._pointer_targets、reports.indirect_relations 及 CLI/MCP 的 candidate relation / include_candidates 选项。
- 保留间接调用 unresolved 记录和其中的 AST 证据；`unresolved --category indirect` 仍可用，但不再给候选目标。`callers/callees --relation candidate` 返回明确移除提示；反向 indirect 不再按目标归因；直接、virtual、registered 调用遍历不受影响。
- v21 DB 副本打开迁移验证：callable 表/视图与 flow_bits 列被删除，nodes/translation_units 等数据完好；EXTRACTION_VERSION 21→22 触发重建。
- OpenCV 全量：650.23 s → **463.43 s**（−186.80 s，**−28.7%**；相对 0.5.3 基线 572.71 s 为 **−19.1%**）。数据库 1,111,175,168 B → **947,171,328 B**（−164,003,840 B，**−14.8%**；相对 0.5.3 基线 −83.1%）。peak_bytes 2.65 GB（v21 2.74 GB）。
- worker 累计 4,393.3→2,967.6 s（−32.5%），最慢 TU 29.97→11.85 s；streaming 620.3→435.1 s。Store 合计 164.6→135.1 s（已无 add_callables）。text_ids 538,936→273,054（候选专用字符串消失）。
- 数据一致：nodes 68,478、edges 1,897,328、symbol_refs 1,110,932、unresolved_calls 2,539,335 等计数与 v21/基线一致；742 TU 逐 TU 计数无差异；quick_check ok、foreign_key_check 0、freelist 0。25/25 查询正常，mean 0.013 s / max 0.070 s。
- 全量回归 **171 passed in 41.05 s**：删掉只验证候选的用例，保留并改写了移除后的关系提示、unresolved 调用点、虚方法、registered 等回归。此前的 candidate 说明和数量是历史版本的记录。

## 第五轮 ref_targets / edges / includes 结构压缩（提取版本 21）

- ref_targets.id 从 USR 文本改为 text_ids 整数主键（与 symbol_refs.target_id 同一个 id）；find_ref_targets 对外仍返回 id=USR 文本，CLI 的 id:<USR> 参数保持可用。ref_targets 从 80.9 MiB → 19.7 MiB。
- edges_by_id 改为 PRIMARY KEY(...) WITHOUT ROWID，并删除无查询依赖的 ix_edges_kind（kind 只有 11 种值）；现在只有 ix_edges_src/dst/tu 三个索引。注意：SQLite 会把 PK 列复制到二级索引，三个索引从 24.4/24.2/21.8 MiB 增到各 41.7 MiB；因此 edges 总占用只从 197.4 → 179.7 MiB（−17.7），空间收益主要来自删除 ix_edges_kind。insert_edges 10.9→9.8 s，查询未退化。
- includes 改为 includes_by_id（src_id/dst_id/line/tu_id，PRIMARY KEY WITHOUT ROWID），同名 includes 视图暴露 src_file/dst_file/tu 文本；删除可由 PK 前缀覆盖的 ix_includes_src。includes 53.3 → 2.5 MiB。
- 数据一致：edges 1,897,328、includes 48,036、ref_targets 250,821 与 v20 相同；742 TU 逐 TU 计数与基线一致；quick_check ok、foreign_key_check 0、freelist 0。
- 文件：1,246,765,056 B → **1,111,175,168 B**（−135,589,888 B，**−10.9%**；对比 0.5.3 基线 −80.1%；pages 271,283）。
- 全流程：654.83 s → **650.23 s**（−0.7%；相对 0.5.3 +13.5%）。peak_bytes 2.74 GB（v20 2.68 GB）。
- Store 时间总和 167.4 → 164.6 s；insert_edges 10.9→9.8、insert_includes 0.6→0.2、stats 1.3→1.1、commit 7.3→6.6。
- 25/25 查询正常，mean 0.020 s / max 0.157 s（v20 0.030/0.166）。
- 全量回归 **179 passed in 43.29 s**；v20 DB 副本打开验证了 v21 迁移会 drop 旧 edges_by_id/includes/ref_targets 并按新结构重建（提取器版本 20→21，需重建）。

## 第四轮 callable_flows 字典化与 owner 集合内联（提取版本 20）

- callable_flows 改成 callable_flows_by_id：dst/src/kind/file/src_name/dst_name 全部改走 text_ids；同名视图 callable_flows 保留原文本列和查询接口。
- 删除 callable_owners 和 node_owners 两张 owner 映射表；callable_flows_by_id 和 node_variants 各加 owners TEXT 列（逗号分隔、稠密 translation_units.id）。add 时以 instr 去重追加；gc 清理 owners='' 的孤儿；reports 的 owner 查询改为读 node_variants.owners。
- 写入不再插入 426 万 + 542 万行 owner 映射，改为必要的 owner 文本更新；导出语义不变。
- 增量读写的补丁：若 delete_tu 按 owners 文本扫描整表，实测单次删除会从 0.639 s 退到 0.892 s。为 translation_units 增加 node_bits / flow_bits 反向 bitset（BLOB，约 5.0 MB + 22.2 MB），只按 TU 拥有的 variant/flow id 更新 owners；同 TU delete_tu 0.892→0.639 s（其中 0.377 s 是原有的 edges_by_id 删除）。这 28 MB 反向索引计入了最终体积。
- 数据一致：callable_flows 397,351；node_variants 82,254；owners 展开分别 4,256,293 和 5,422,918，与 v19 两张 owner 表计数一致；742 TU 逐 TU 计数与基线一致。
- 文件：1,661,804,544 B → **1,246,765,056 B**（−415,039,488 B，**−25.0%**；对比 0.5.3 基线 −77.7%；pages 304,386）。
- 全流程：656.97 s → **654.83 s**（−0.3%；相对 0.5.3 仍 +14.3%）。peak_bytes 2.68 GB（v19 2.71 GB）。
- Store 时间总和 162.8 → 167.4 s（反向 bitset 的写成本；其中 add_unit_nodes 48.1→52.6、add_callables 28.9→30.2），但总时长仍略降，处于运行波动范围。不加反向 bitset 的中间版是 647.72 s / 1.22 GB，但 delete 会退回整表扫描，故保留 bitset 版本。
- 25/25 查询正常，mean 0.030 s / max 0.166 s（v19 0.027/0.148）。quick_check ok、foreign_key_check 0、freelist 0。
- 全量回归 **179 passed in 43.43 s**；incremental snapshot 新增 node_variants / callable_flows 的 owner path set 对比，确认修改后仍等于 fresh 重建。
- 旧 v19 DB 用副本打开验证了迁移：自动 drop 旧 callable_flows/callable_owners/node_owners/node_variants，并按 v20 schema 重建（提取器版本 19→20，需重建）。
- 页级分配变化（不含 translation_units 的反向 bitset）：callable_flows + owners 466.7→61.5 MiB；node variants + owners 211.4→124.2 MiB；text_ids 66.7→119.1 MiB（新增 callable 文本值）。

## 第三轮字典化 + 内存峰值修复（提取版本 19）

在 v18 的 6.10 GB / 734.83 s 基础上，把 edges、unresolved_calls、symbol_refs 的大文本列改为 text_ids 整数 ID：新增 text_ids(id,value)，用 edges_by_id / unresolved_calls_by_id 存 ID 列，并用同名视图 edges / unresolved_calls 给现有查询提供原来的文本列；symbol_refs 的 target/file 也改成 text_ids ID。owner 列表使用稠密的 translation_units.id（1..742），不跟 text_ids 的大编号混用（原因见下）。

| 指标 | 0.5.3 源码基线 | v18 去重后 | v19 字典化（最终） |
|---|---:|---:|---:|
| 全流程 | 572.71 s | 734.83 s | **656.97 s** |
| 数据库 | 5.59 GB | 6.10 GB | **1.66 GB** |
| peak_bytes | — | 2.69 GB | **2.71 GB** |

- 相对 v18：时间 **−10.6%**，数据库 **−72.8%**。
- 相对 0.5.3 基线：时间 +14.7%，数据库 **−70.3%**。
- 大小：1,661,804,544 B（1.55 GiB）；pages 405,714；quick_check ok、foreign_key_check 0、freelist 0。
- 数据完整：edges_by_id 1,897,328；unresolved_calls_by_id 2,539,335；symbol_refs 1,110,932；text_ids 272,910。742 个 TU 逐 TU 计数与 v18/基线一致；25/25 查询正常（mean 0.027 s / max 0.148 s）。
- 查询性能：视图首次实现后 mean 0.163 s / max 1.562 s；把 Store.neighbors 与 Store._outgoing 改为先按整数 src_id/dst_id/kind_id 过滤、只对结果解码后，mean 0.027 s / max 0.148 s（v18 为 0.034/0.264）。
- 全量回归：179 passed in 44.62 s。
- 初始化时 v18 旧表被丢弃并由版本 19 全量重建；旧文本表被替换为 ID 表 + 兼容视图。

### 内存峰值根因和修复

第一次 v19 复测 peak_bytes 为 7.82 GB（v18 2.69 GB）。逐 TU 实测主进程内存从 74 MB 涨到 6,041 MB，flush_references 后降到 2.2 GB。查得原因是 owner bitmask 用了 text_ids.id（最大 272,910）：对每个 site 做 1<<uid 得到的 Python int 约数十 KB，1.11M 个 site 的 pending dict 实测占 5.37 GB。改回 dense translation_units.id（最大 742）后，逐 TU 主进程内存峰值约 1.02 GB，peak_bytes 回到 **2.71 GB**，总时间也从 690.18 s 降到 656.97 s，数据库 1.66 GB 不变。

下面是 v18 的去重记录，作为历史保留。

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
