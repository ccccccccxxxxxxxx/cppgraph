# 开发、测试与打包

[交接入口](HANDOFF.md) · [架构](ARCHITECTURE.md) · [验证基准](BENCHMARKS.md)

下面以 Windows PowerShell 为例。在仓库根目录执行，选择能读取项目源码的 Python 3.11+。使用已配置好的环境时可跳过安装。

## 确认运行的是哪份代码

```powershell
git status -sb
python -VV
python -c "import sys, sqlite3, cppgraph; print(sys.executable, sqlite3.sqlite_version, cppgraph.__version__, cppgraph.__file__)"
python -m cppgraph version
python -m cppgraph help --cn
```

Windows 上若 `python` 无法启动，先执行 `Get-Command python -All`。如果只有 WindowsApps 别名，可在安装有 Python 启动器的机器上用 `py -0p` 查找解释器。也可在当前 PowerShell 会话内指定已获准访问工程的解释器路径，如 `$py = (Resolve-Path .\.venv\Scripts\python.exe).Path`，然后使用 `& $py -m cppgraph version`。不要为此修改全局 PATH。

全新环境可运行 `python -m venv .venv`，随后使用 `.\.venv\Scripts\python.exe -m pip install -e ".[dev]"`。后文的 `python` 指该环境的解释器。源码开发依赖 libclang，离线机器按 [安装手册](USAGE.md) 准备依赖。不要把编译器探测设成自动执行不受信任的项目命令。

## 测试选取

| 改动 | 先运行的测试文件，均在 tests 目录 |
|---|---|
| 参数、宏、编码、构建目标 | `test_compdb.py`、`test_source_encoding.py`、`test_source_sets.py`、`test_keil.py`、`test_build_targets.py`、`test_gcc_build.py` |
| AST、签名、模板和虚调用 | `test_cpp_calls.py`、`test_call_accuracy.py`、`test_navigation_regressions.py`、`test_pipeline.py` |
| 函数指针、引用与语义 | `test_indirect.py`、`test_references.py`、`test_ast_query.py`、`test_symbol_navigation.py`、`test_semantics.py` |
| 写库、恢复、进度和分页 | `test_incremental.py`、`test_scaling.py`、`test_index_progress.py`、`test_reports.py`、`test_report_scaling.py`、`test_reliability.py` |
| CLI、帮助、MCP 与安装 | `test_help_format.py`、`test_mcp.py`、`test_agent.py`、`test_uninstall.py` |

```powershell
python -m pytest -q tests/test_call_accuracy.py tests/test_build_targets.py --tb=short -rs
python -m pytest -q --tb=short -rs --basetemp=".pytest-tmp-$([guid]::NewGuid())"
git diff --check
git status -sb
```

pytest 会清理传入的 basetemp，始终指定新的专用目录。真实构建测试需要 PATH 中有 cmake、ninja、arm-none-eabi-gcc 和 arm-none-eabi-g++。缺工具时查看 `-rs`，记录跳过原因。仅测试 CLI 返回码无法证明查询正确，应断言命中、排除项、证据路径和分页边界。

## 修改检查表

1. 先构造最小复现，把已知正确的关系、错误候选和缺失输入分别列出。比较更改前后的结果。
2. 改提取逻辑时检查 `config.EXTRACTION_VERSION`。若既有索引或检查点不能表达新语义，更新版本并验证重建。仅查询呈现变化无需机械升版。不维护跨版本迁移。验证旧库查询拒绝、索引重建、失败回滚、同版本增量与全量一致。
3. 改增量路径时对照独立全量库，覆盖无变化、换宏、共享头变化、删除 TU、失败后恢复、切换模式和同源多目标。验证汇总总数与原始记录一致。
4. 改 CLI/MCP 时核对 `report_options.py`、`cli.py`、`mcp_server.py`、`help_topics.py`、`help_cn.py` 和用户文档。检查 `python -m cppgraph help index --cn` 与相应 MCP 帮助。已启动的 MCP 服务需要重启才能加载新代码。
5. 记录实际命令、结果和未测项。`git diff --check` 不覆盖未跟踪文件，另核对新增文件。不要自动提交、推送或发布。

## 仅在需要交付 wheel 时执行

发布前用 `git describe --tags --abbrev=0` 确认最近发布标签，审查标签以来的所有提交和工作区改动。按 [版本规则](../AGENTS.md) 选择最高变更级别，同步 [变更记录](../CHANGELOG.md)、安装示例和交接文档。检查 `dist` 下所有子目录和已有标签，同一正式版本不得对应不同内容。独立构建目录仅供验证，不替代正式升版。

确认 `pyproject.toml` 与 `cppgraph/__init__.py` 版本一致。Windows x64 的单文件包使用 [打包脚本](../scripts/build_bundled_wheel.py) 内置 clang 绑定和原生库。普通 `pip wheel .` 生成的包依赖外部 libclang。

脚本校验源码版本，拒绝复用已有 stage 或覆盖同版本 wheel，构建后校验包元数据、归档完整性并输出 SHA256。 使用独立的全新目录。下例采用已安装 setuptools 和 libclang 的构建环境。构建后在干净环境测试，避免导入当前目录的源码。

```powershell
$run = Join-Path $PWD "build/wheel-$([guid]::NewGuid())"
$stage = Join-Path $run "stage"
$out = Join-Path $run "out"
python scripts/build_bundled_wheel.py --no-build-isolation --stage $stage --dist $out
if ($LASTEXITCODE) { throw "Wheel build failed" }
$wheels = @(Get-ChildItem -LiteralPath $out -Filter "cppgraph-*.whl")
if ($wheels.Count -ne 1) { throw "Expected one wheel" }
$wheel = $wheels[0]
Get-FileHash -LiteralPath $wheel.FullName -Algorithm SHA256
$venv = Join-Path $run "verify"
python -m venv $venv
if ($LASTEXITCODE) { throw "Virtual environment creation failed" }
$py = Join-Path $venv "Scripts/python.exe"
& $py -I -m pip install --no-index --no-deps $wheel.FullName
if ($LASTEXITCODE) { throw "Offline installation failed" }
& $py -I -c "import cppgraph, clang; print(cppgraph.__version__, cppgraph.__file__, clang.__file__)"
& $py -I -m cppgraph help index --cn
```

继续用临时工程验证原生库可解析源码，且调用方向正确。

```powershell
$demo = New-Item -ItemType Directory -Path (Join-Path $run "demo")
Set-Content -LiteralPath (Join-Path $demo.FullName "a.c") -Encoding ascii -Value "void leaf(void){} void root(void){leaf();}"
$row = @{directory=$demo.FullName; file="a.c"; arguments=@("gcc","-c","a.c")}
ConvertTo-Json -InputObject @($row) -Depth 4 | Set-Content -Encoding utf8 -LiteralPath (Join-Path $demo.FullName "compile_commands.json")
& $py -I -m cppgraph index -p $demo.FullName --target smoke --compile-db $demo.FullName -j 1
if ($LASTEXITCODE) { throw "Smoke indexing failed" }
& $py -I -m cppgraph status -p $demo.FullName --target smoke
& $py -I -m cppgraph callers leaf -p $demo.FullName --target smoke
```

预期为 1 个成功 TU，0 个 partial 和 failed，leaf 的调用者是 root，证据在 a.c。确认实际导入路径位于验证环境。通过后再将指定 wheel 复制到仓库 dist，若同名文件已存在先核对哈希，保留已有制品。记录版本、平台、原生库版本、哈希与验证结果。
