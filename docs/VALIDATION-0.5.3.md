# cppgraph 0.5.3 验证记录（提取版本 15）

日期：2026-12-20

本次优化 `_operator_text()`：对 `BINARY_OPERATOR` / `COMPOUND_ASSIGNMENT_OPERATOR` 直接调用 libclang C API `clang_getCursorBinaryOperatorKind()` / `clang_getBinaryOperatorKindSpelling()` 取得运算符，不再逐个扫描 token；API 不可用、返回 Invalid 或调用异常时回退原 token 扫描。旧扫描会漏掉宏展开后的赋值，因此数据流事实有补回：`callable_flows` 387,797 → 397,351，`callable_owners` 4,229,313 → 4,256,293；节点、边等其余计数不变。提取版本升到 15，旧库下次 index 自动重建。

## 自动化测试

- 命令（PATH 中加入 STM32Cube bundles 的 CMake 4.4.0、Ninja 1.13.2、Arm GNU 14.3.1）：`python -m pytest -q --tb=short -rs`
- 结果：**178 passed in 42.23s**；0 skipped、0 failed。
- 回归测试用 monkeypatch 让 `Cursor.get_tokens()` 抛异常，确认 `BINARY_OPERATOR` 与复合赋值运算符均由 libclang API 识别。

## 0.5.3 wheel

- `dist/cppgraph-0.5.3-py3-none-win_amd64.whl`，27,480,755 字节，内置 libclang 18.1.1。
- SHA256：`3E095DC4DA9056AD6875D696E729185F56938108E97CE6A967778148EC8EA94D`。
- 在全新 venv 中用 `--no-index --no-deps` 离线安装：导入路径位于该 venv 的 site-packages，`cppgraph.__version__ == 0.5.3`，`cppgraph version` 输出 0.5.3，中文 `help index --cn` 可用。
- 1 TU smoke：2 nodes / 1 edge，1 successful / 0 partial / 0 failed，`libclang (bundled)`，`callers leaf` 命中 `root`。
- 构建目录：`build/wheel-0.5.3-a24a571fff9c4c2e9047388a247000ea/`。

## OpenCV 全量重建（0.5.3 wheel）

- 数据：OpenCV 5.x（源码提交 `7c255ac`）、`build-msvc/compile_commands.json`；VC vcvars64 环境、standard 模式、`jobs=8`、全新数据库。
- 749 个选中 TU，实际索引 742 个（8 worker）；**676 successful、66 partial、0 failed、7 missing**。
- **68,478 nodes、1,897,328 edges、2,539,335 unresolved、68 diagnostics**，与优化前一致；逐 TU 的状态和 nodes/edges/includes/unresolved/diagnostics 计数全部一致。
- 全流程耗时（`measure_run.py` 的同一计时口径，含读取编译库、解析提取、建索引、汇总与 commit）：**755.36 s → 502.31 s，节省 253.05 s（−33.50%）**。
- worker 累计 4,915.22 → 3,062.34 s（−37.70%）；最慢单个 TU 127.71 → 22.57 s。
- 分段（优化前 → 0.5.3 wheel）：流式解析/提取 656.05 → 415.27 s；建 SQLite 索引 29.40 → 28.63 s；合并 5.23 → 4.87 s；聚合 12.91 → 12.67 s；commit 51.17 → 40.23 s。
- 0.5.3 wheel 的 502.31 s 也比优化后的源码测量值 572.71 s 快 70.40 s（−12.29%）；两次测量不在同一时点，不能把这点差值全部归因于 wheel。相对未优化基线的 −33.5% 是主要结论。
- 复现产物：`build/timing-0.5.3-1797714209599/result-full-j8-0.5.3.json`、`full-j8-0.5.3.db`；对照为 `build/timing-0.5.2-1797705247162/result-full-j8.json`（优化前）与 `result-full-j8-optimized.json`（优化后源码）。
