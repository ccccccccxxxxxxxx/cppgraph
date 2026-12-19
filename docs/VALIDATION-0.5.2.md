# cppgraph 0.5.2 验证记录（提取版本 14）

日期：2026-12-20

本次改动把工具链头文件或编译器内建导致的诊断和项目错误分开。libclang 解析参数追加 `-ferror-limit=0`，不再因默认错误上限停止当前 TU；诊断新增 `origin`（`project` / `toolchain`）。只有工具链诊断的 TU 不再计为 partial。`status` 单独显示数量、TU 数和 `cppgraph diagnostics --origin toolchain` 提示；`diagnostics` 默认只显示 project，并支持 `--origin toolchain|all` 和 `--group-by origin`。旧库缺列时只读兼容，可写打开时迁移；提取版本升级到 14，下一次 index 自动全量重建。

## 自动化测试

- 命令（把 STM32Cube bundles 的 CMake 4.4.0、Ninja 1.13.2、Arm GNU 14.3.1 的 bin 加入当前进程 PATH）：`python -m pytest -q --tb=short -rs`
- 结果：**177 passed in 55.55s**；0 skipped、0 failed。
- 新增 `tests/test_toolchain_diagnostics.py`（4 个用例）覆盖：系统头诊断归为 toolchain 且不被计为 partial；系统头 25 条 `#error` 全部保留且无 `fatal`，头文件后的函数仍被解析；项目 `#error` 仍为 project error；未声明的 `__dmb` 归为 toolchain 候选。
- 旧 schema 测试覆盖删除 `diagnostics.origin` 后的只读查询和迁移重建；增量证据快照把 `origin` 纳入对照。
- `git diff --check` 通过。

## STM32F407_LED 验收

独立新库、standard 模式、4 个 job，使用该工程的 GCC 编译库和显式 GCC driver 探测：

- 改动前：4 successful、22 partial、0 failed；`error=407`、`fatal=11`；1573 nodes、722 edges。
- 改动后：**26 successful、0 partial、0 failed**；`Project diagnostics: none`；`Toolchain diagnostics: 555 in 22 TU(s) (warning; not project errors)`；**1573 nodes、722 edges 不变**。
- 索引摘要出现：`cppgraph: warning: 555 toolchain diagnostics in 22 TU(s); not counted as project errors`，下一行提示 `cppgraph:   inspect details: cppgraph diagnostics --origin toolchain`。
- 默认 diagnostics 返回 0 条项目诊断并显示隐藏的 555 条工具链诊断；`--origin toolchain` 可展开原始消息（severity 原值保留，并带 `[toolchain]`）。
- 复测得到 `Clean parse rate: 26/26 (100.0%)`。该数字只反映新的项目诊断口径，工具链警告仍单独可见。

## 0.5.2 wheel

- `dist/cppgraph-0.5.2-py3-none-win_amd64.whl`，27,480,246 字节，内置 libclang 18.1.1。
- SHA256：`45756988650F71E5958608EC5EF0BEB79A7A404EE311A90A1EB586B505C87A47`。
- 在全新 venv 中用 `--no-index --no-deps` 离线安装，导入路径位于该 venv 的 site-packages；`cppgraph version` 输出 0.5.2，`status` 报 `libclang: libclang (bundled)`，中文 `help index --cn` 可用。
- 用带 `-isystem` 系统头的 1 TU 工程安装验证：2 nodes、1 edge、0 partial、0 failed；输出 1 条 toolchain warning；默认 diagnostics 显示 0 结果并提示隐藏 1 条；`--origin toolchain` 可展开；`callers leaf` 找到直接调用者 `root`。
