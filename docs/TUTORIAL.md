# cppgraph 使用教程（安装 / 使用 / 卸载）

> 适用环境：**Windows x64 + Python 3.11+**，分析 C/C++ 工程；也适用于只有 `python.exe` 能透明解密的加密电脑。
>
> 当前版本：`0.5.3`
>
> [多目标、GCC 与升级说明](BUILD-TARGETS.md) · [开发交接](HANDOFF.md)

---

## 目录

- [0. 这个工具是什么](#0-这个工具是什么)
- [1. 安装前确认](#1-安装前确认)
- [2. 安装](#2-安装)
- [3. 初始化项目](#3-初始化项目)
- [4. 使用](#4-使用)
- [5. 卸载](#5-卸载)
- [6. 常见问题](#6-常见问题)
- [7. 附录](#7-附录)

---

## 0. 这个工具是什么

`cppgraph` 是一个**本地 Python 库 + 命令行 + MCP 服务**，用 libclang 为 C/C++ 工程建立调用图，让 AI 在读代码/评审时能快速回答：

- 谁调用了这个函数？
- 这个函数调用了谁？
- A 到 B 的完整调用路径是什么？
- 改这里会影响哪些调用者、虚函数改写者、头文件和测试？

它和 CodeGraph 的区别：

- CodeGraph 是 Node 程序；在只放行 `python.exe` 的加密环境里读不到明文。
- cppgraph 在 Python 工作进程内加载 `libclang.dll`，默认解析不执行编译命令。显式传入 `--gcc-driver` 会启动指定的可信编译器探测目标和系统头。

支持 MCP 客户端：**Claude Code、Codex、DeepSeek Harness**。

---

## 1. 安装前确认

在新电脑上先确认：

```cmd
python --version
python -c "import sys; print(sys.executable)"
```

要求：

- Python **3.11+**（3.12 / 3.13 都可以；64 位）；
- 有目标工程的 `compile_commands.json`，或 Keil 的 `.uvprojx`；
- 加密电脑上，必须使用**被 DLP 放行的 python.exe**（最好就是运行 graphify 的那个）。

> 如果新电脑没有 Python：先安装 3.11+ 64 位，勾选 “Add python.exe to PATH”。
> 加密电脑上不要换成未授权的新解释器。

---

## 2. 安装

### 方式 A：单文件 wheel（推荐，内置 libclang）

适用于 **Windows x64**，安装后不需要再单独装 libclang。

交付目录中的安装包：

```text
dist\cppgraph-0.5.3-py3-none-win_amd64.whl
```

复制到新电脑后：

```cmd
cd /d C:\path\to\wheel
python -m pip install cppgraph-0.5.3-py3-none-win_amd64.whl
```

验证：

```cmd
cppgraph --version
cppgraph -h

python -c "import cppgraph, clang.cindex as ci; ci.Config.set_compatibility_check(False); ci.Index.create(); from cppgraph.config import libclang_version; print(libclang_version())"
```

期望输出：

```text
cppgraph 0.5.3
libclang (bundled)
```

说明：

- wheel 内置 `clang` 绑定 + `libclang 18.1.1` DLL，**无需** `pip install libclang`；
- 只支持 Windows x64；Linux/macOS 需在对应平台重新构建；
- 如果机器上已装 `libclang` PyPI 包，先 `python -m pip uninstall -y libclang`，避免顶层 `clang` 包冲突；
- wheel 只含库/CLI/MCP，**不含** `scripts\`、`一键配置.cmd`、`docs\`；需要双击向导就使用方式 B；
- 许可证（MIT + LLVM）已随 wheel 附带。

重新构建单文件 wheel（开发机，需先装 libclang）：

```cmd
cd /d "D:\Development\dev App\CodeReview"
python -m pip install libclang
python scripts\build_bundled_wheel.py --stage build/package-0.5.3 --dist build/out-0.5.3
```

离线构建：

```cmd
python scripts\build_bundled_wheel.py --stage build/package-0.5.3 --dist build/out-0.5.3 --no-build-isolation
```

---

### 方式 B：复制源码目录 + editable 安装（完整功能，含向导）

需要 `一键配置.cmd`、`scripts\wizard.ps1`、文档和测试时使用。

1. 把整个 `CodeReview` 目录复制到新电脑，例如：

   ```text
   C:\Tools\CodeReview
   ```

2. 安装依赖和包：

   ```cmd
   cd /d C:\Tools\CodeReview

   python -m pip install libclang
   python -m pip install -e .
   ```

   没有管理员权限：

   ```cmd
   python -m pip install --user libclang
   python -m pip install --user -e .
   ```

3. 验证（换到用户主目录，确认不是靠当前目录找到包）：

   ```cmd
   cd /d "%USERPROFILE%"
   python -c "import cppgraph; print(cppgraph.__file__)"
   ```

   期望：

   ```text
   C:\Tools\CodeReview\cppgraph\__init__.py
   ```

4. 让 `cppgraph` 命令可用：

   ```cmd
   python -c "import sysconfig; print(sysconfig.get_path('scripts'))"
   ```

   把打印出的 Scripts 目录加入用户 PATH（例如）：

   ```cmd
   setx PATH "%PATH%;C:\Users\<user>\AppData\Local\Programs\Python\Python313\Scripts"
   ```

   **新开一个 cmd**，然后：

   ```cmd
   cppgraph --version
   cppgraph -h
   ```

   不想改 PATH 时，用 `python -m cppgraph ...`，功能完全一样。

---

### 方式 C：离线 wheelhouse（不能联网时）

在能联网的开发机上：

```cmd
cd /d "D:\Development\dev App\CodeReview"

python -m pip wheel . -w dist --no-deps
python -m pip download libclang -d wheels
```

把 `dist` 和 `wheels` 两个目录复制到新电脑：

```cmd
cd /d C:\path\to\transfer
python -m pip install --no-index --find-links wheels --find-links dist cppgraph
```

> 如果使用方式 A 的单文件 wheel，则不需要 `libclang` wheel；直接安装那一个文件即可。

---

### 加密电脑安装注意事项

1. 使用被放行的 `python.exe` 安装：

   ```cmd
   "C:\Users\<user>\AppData\Local\Programs\Python\Python313\python.exe" -m pip install cppgraph-0.5.3-py3-none-win_amd64.whl
   ```

2. 工具可以放在普通路径（如 `C:\Tools\CodeReview`）；**项目索引**放在项目内：

   ```text
   <加密项目>\.cppgraph\graph.db
   ```

3. 不要用 `%TEMP%` 暂存源码；所有读取都在 Python 进程内完成。
4. 不要从旧电脑复制 `.cppgraph`、`.mcp.json`、Codex/DSH 配置；在新电脑重新初始化。
5. 先 `cppgraph check`（或 `cppgraph doctor --sample <真实源文件>`）确认：

   ```text
   NUL bytes: 0
   libclang load: OK
   parse: OK
   ```

---

## 3. 初始化项目

### 3.1 准备编译库

CMake 工程：

```cmd
cmake -S D:\proj -B D:\proj\build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
```

Keil 工程：让 cppgraph 从 `.uvprojx` 生成：

```cmd
cppgraph init --keil
```

### 3.2 init

```cmd
cd /d D:\proj

:: CMake：--compile-db 是 build 目录或 compile_commands.json
cppgraph init --compile-db D:\proj\build

:: 或一步完成：初始化 + 建索引
cppgraph init --compile-db D:\proj\build --index --jobs 4

:: 不知道编译库在哪：自动搜索 compile_commands.json / .uvprojx
cppgraph init --auto --index --jobs 4

:: GBK / GB18030 旧工程
cppgraph init --source-encoding gbk --index --jobs 4
```

重要概念：

- `--compile-db` 指定的是**编译数据库**（每个源文件怎么编译），不是“要编译哪些文件”；
- 真正的索引范围由 `--project`（默认当前目录）和 `--exclude` 决定；
- `init` 会写 `<project>\.cppgraph\config.json`，后面 `check/index/status` 自动读取；
- `--auto` 自动找 `compile_commands.json` / `.uvprojx`；多个候选会列出编号让你选；
  非交互环境遇到多个候选会报错，改用 `--compile-db` 或 `--keil --uvprojx`；
- `--auto --keil` 只搜索 Keil 工程；`--auto --target NAME` 指定 Keil target；
- `--auto` 不能和 `--compile-db` / `--uvprojx` 同时使用；已有配置加 `--force` 才会重写；
- GBK/GB18030 工程：`--source-encoding gbk`；UTF-8 文件会优先按 UTF-8 解析，不会被误转码；
  只有非法 UTF-8 文件才使用指定旧编码；解码失败只影响该 TU，不中断全量索引。

### 3.3 check / index / status

```cmd
cppgraph check      :: 环境/解密/解析/索引状态
cppgraph index      :: 建索引（读配置，增量）
cppgraph status     :: 节点/边/文件数、stale files
```

第一次全量索引时可覆盖参数：

```cmd
cppgraph index --force --jobs 4
```

`--jobs 2` 更省内存；大工程先用 2/4 跑通，再提高。

---

## 4. 使用

### 4.1 命令行查询

> 命令格式：`cppgraph <子命令> [选项] [位置参数]`。子命令必填，选项和位置参数顺序
> 按子命令而定；`cppgraph <子命令> -h` 查看具体帮助。

```cmd
:: 搜索符号
cppgraph search Scope_Init
:: search 只搜符号名，不搜文件名；按文件读用 show --file

:: 看一个符号的定义、签名、直接上下游
cppgraph show Scope_Init

:: 按文件看行号 + includers + TU
cppgraph show --file Src/scope.h --start 1 --end 120

:: 谁调用了它 / 它调用了谁
cppgraph callers Scope_Init
cppgraph callers Scope_Init --depth 3 --limit 50
cppgraph callees Scope_Init

:: 调用树（截断会明确提示；完整下游用 callees --depth N）
cppgraph tree Scope_Init --depth 3
cppgraph tree TIM2_IRQHandler --direction callers --depth 3
cppgraph tree main --max-children 5 --max-nodes 40

:: A 到 B 的完整路径（必须给 FROM 和 TO）
cppgraph path main HAL_NVIC_EnableIRQ --max-depth 8

:: 改动影响面
cppgraph impact Scope_TimerTick --depth 2

:: 派生/实现/虚函数改写
cppgraph implementations Base
cppgraph implementations Base::f

:: 改文件影响的测试/依赖/TU
cppgraph affected Src/scope.h
cppgraph affected Src/scope.h --tests-only
:: 无参模式不是 git；请显式传文件（或 git diff --name-only 的结果）

:: 头文件循环包含（有环退出码 1）
cppgraph cycles

:: 某个符号（函数、字段、全局/局部变量、类型）被哪些地方引用
cppgraph references A::member
cppgraph references local --limit 20

:: 按需查看 Clang AST（符号，或文件 + 行号）
cppgraph ast A::member
cppgraph ast --file Src/main.cpp --line 42

:: 声明/原型、类型定义和基类/派生类层次
cppgraph declarations helper
cppgraph type-definition Holder::ptr
cppgraph type-hierarchy Derived

:: 审计无法解析的调用（系统库/函数指针/未进 compile DB）
cppgraph unresolved --limit 50

:: 索引里的文件列表
cppgraph files --limit 50

:: 给 AI 的上下文包
cppgraph context "scope initialization"
cppgraph context scope initialization

:: 增量同步
cppgraph index
```

### 4.2 先选对工具

| 你想问 | 用哪个 |
|---|---|
| 谁调用了 X | `callers` / `tree --direction callers` |
| X 调用了谁 | `callees` / `tree --direction callees` |
| A 到 B 的完整链路 | `path`（必须 from + to） |
| 改 X 影响谁 | `impact` |
| 谁派生/实现了 X | `implementations` |
| 改文件影响哪些测试 | `affected` |
| 头文件循环包含 | `cycles` |
| 了解一个区域 | `context` |
| 某个符号在哪里被引用 | `references SYMBOL`（字段、全局/局部变量、函数、类型） |
| 看 Clang AST 的节点和子树 | `ast SYMBOL` 或 `ast --file FILE --line N` |
| 查声明/原型位置 | `declarations SYMBOL` |
| 查声明类型的类型定义 | `type-definition SYMBOL` |
| 看类的基类/派生类层次 | `type-hierarchy CLASS` |
| 直接读源码上下文 | `show --file` |

> 叶子函数的下游为空是正常结果，不是漏边；`unresolved_calls` 记录的是“有调用但解析不到目标”。
>
> 显示层约定：
> - `[registered]`：函数作为参数注册（RTOS 任务入口、回调）；`callers task_entry` 可查。
> - `path` 也遍历 `[registered]` 边，输出标 `[registered]`；任务入口到业务函数的链路可查。
> - `unresolved --file/--tu` 支持相对路径（`HARDWARE/...`）和文件名（`rs422.c`）。
> - `show --file` 的 start 超过 EOF 会友好提示，end 超过 EOF 会钳制，不抛裸异常。
> - `[decl]` / `declaration only`：只索引到声明；检查定义文件是否在 compile DB。
> - `call_tree` 被 `--max-nodes` / `--max-children` 截断时会明确写
>   “not exhaustive”；完整下游用 `cppgraph callees --depth N`。
> - 无法解析的调用用 `cppgraph unresolved` 逐条审计。

### 4.3 典型工作流

**做一次代码评审：**

```cmd
cppgraph impact ChangedFunction --depth 2
cppgraph callers ChangedFunction --depth 2
cppgraph context "ChangedFunction and its callers"
```

**追一条跨模块链路：**

```cmd
cppgraph path InterruptHandler ParserRun --max-depth 12
```

**改头文件前评估：**

```cmd
cppgraph affected Include/foo.h
```

**理解一个模块：**

```cmd
cppgraph tree Module_Init --depth 3
cppgraph context "Module_Init"
```

### 4.4 接入 Claude Code / Codex / DeepSeek Harness

推荐用 `agent` 选择 scope：

```cmd
cd /d D:\proj

cppgraph agent --local --print   :: 先预览
cppgraph agent --local           :: 交互式选择客户端
cppgraph agent --global          :: 用户级配置（默认不固定 DB）
cppgraph agent --local --client all
```

不带 `--client` 时会显示二级菜单：

```text
1. Claude Code
2. Codex
3. DeepSeek Harness
4. 全部
0. 取消
```

可多选（如 `1,3`）；非交互环境必须显式传 `--client`。

- `--local`：Claude 写项目根 `.mcp.json`；Codex 写项目根 `.codex/config.toml`（需在 Codex 中把项目标记为 trusted）；DSH 只有用户级共享配置。
- `--global`：Claude 用 **user scope**；Codex/DSH 写用户级配置。默认所有配置都不写 `--db`。
- MCP 服务从 `initialize` 的 `rootUri` / `workspaceFolders`、MCP `roots/list` 或进程 cwd 解析当前项目；每个查询工具还接受 `projectPath`。只有显式传 `--db` 才固定 DB。
- `--client claude|codex|dsh` 可只配置一个；`--print` 只预览。

旧的 `install` 命令仍然可用，同样默认项目无关、不固定 DB：

```cmd
cppgraph install --client print
cppgraph install --client all --python "C:\Users\<user>\AppData\Local\Programs\Python\Python313\python.exe"
```

然后**重启客户端**。在 Claude Code 里 `/mcp` 应能看到 `cppgraph`。

MCP 工具（20 个）：

```text
cppgraph_search  cppgraph_node     cppgraph_callers   cppgraph_callees
cppgraph_call_tree cppgraph_path   cppgraph_impact    cppgraph_context
cppgraph_implementations cppgraph_affected cppgraph_cycles cppgraph_unresolved
cppgraph_references cppgraph_ast cppgraph_declarations cppgraph_type_definition cppgraph_type_hierarchy cppgraph_status cppgraph_diagnostics cppgraph_help
```

用 `cppgraph help --cn` 查看中文总览，用 `cppgraph help index --cn` 查看索引说明。在 MCP 中调用 `cppgraph_help`，传入 `{"topic":"index","language":"cn"}` 可获得相同内容。

给 AI 的示例：

```text
先用 cppgraph_status 看索引。
然后用 cppgraph_path 查 keyboard_task 到 KeyScan_3X7 的调用链。
再用 cppgraph_callers 查 KeyScan_3X7 的调用点。
```

### 4.5 交互式向导（非技术同事）

如果工具目录包含 `一键配置.cmd`（方式 B）：

- 双击 `一键配置.cmd`；
- 或把项目文件夹拖到它上面；
- 按提示回答 6 个问题：项目目录 → Python → 编译信息 → 索引 → 客户端 → 确认。

默认只**打印**客户端配置，不修改；选择 2/3/4/5 才写入。日志在工具目录的 `wizard-log-*.txt`。

自动化/冒烟：

```cmd
powershell -File scripts\wizard.ps1 -Project D:\proj -Defaults
```

### 4.6 补充源码集（主 compile DB 之外）

库源码/外部组件没有进入主 `compile_commands.json` 时：

```cmd
cppgraph sources add ^
  --name foo ^
  --source-dir "libs/foo/src" ^
  --include "libs/foo/include" ^
  --define FOO_STATIC
cppgraph sources list
cppgraph index
```

- 每套 source set 有自己的 include/define/macro；
- 有外部 compile DB 时用 `--compile-db`，最精确；
- 没有时用主工程模板或 `--compiler/--target/--std/--flag` profile；
- 项目外目录加 `--allow-external`；
- `status`/`files` 会标出 extra TU。

### 4.7 日常维护

```cmd
cppgraph index        :: 改代码后增量更新
cppgraph status      :: 看 stale files
cppgraph check       :: 环境 + 索引校验
cppgraph files       :: 索引文件列表
cppgraph uninit      :: 删除当前项目的 .cppgraph（谨慎）
```

---

## 5. 卸载

按顺序执行，避免“包已删、配置还在”或“索引被客户端占用”。

### 0. 关闭客户端 / MCP 服务

关闭 Claude Code、Codex、dsh，避免正在运行的 `cppgraph.mcp_server` 占用索引。

### 1. 从客户端移除配置

在**对应项目目录**执行（默认清理 Claude 的 project/local/user 三个 scope，以及 Codex/DSH）：

```cmd
cd /d "E:\...\CtrlSW"
cppgraph uninstall --client all --yes
```

只想清理某一个 Claude scope：

```cmd
cppgraph uninstall --client claude --scope local --yes
cppgraph uninstall --client claude --scope user --yes
cppgraph uninstall --client claude --scope project --yes
```

或指定项目：

```cmd
cppgraph uninstall --client all --yes --project "E:\...\CtrlSW"
```

只移除一个客户端：

```cmd
cppgraph uninstall --client claude --yes
cppgraph uninstall --client codex --yes
cppgraph uninstall --client dsh --yes
```

### 2. 删除项目索引/配置

```cmd
cppgraph uninit --project "E:\...\CtrlSW" --yes
```

删除：

```text
<project>\.cppgraph\
```

**不会**动源码。也可以手动：

```cmd
rmdir /s /q "E:\...\CtrlSW\.cppgraph"
```

### 3. 卸载 Python 包

用当初安装它的 Python：

```cmd
python -m pip uninstall -y cppgraph
```

验证：

```cmd
python -m pip show cppgraph
python -c "import cppgraph"
```

应分别显示 `Package(s) not found` 和 `ModuleNotFoundError`。

> 如果安装的是单文件 wheel，`pip uninstall cppgraph` 会同时移除它内置的 `clang` 包文件。
> 如果机器上还单独装过 `libclang`，再按需卸载：
>
> ```cmd
> python -m pip uninstall -y libclang
> ```

### 4. 删除工具目录

```cmd
cd /d C:\
rmdir /s /q C:\Tools\CodeReview
```

### 5. 清理 PATH（可选）

只删除你专门为 cppgraph 加的**工具目录**；Python 的 `Scripts` 目录不要删（其他工具也用）。

### 6. 验证

```cmd
where cppgraph
claude mcp list
codex mcp list
dsh --dump-config
dir "E:\...\CtrlSW\.cppgraph"
```

期望：`cppgraph` 不在 PATH；三个客户端里没有 cppgraph；项目 `.cppgraph` 不存在。

### 各层删除什么

| 层 | 命令 | 删除 |
|---|---|---|
| 客户端配置 | `cppgraph uninstall --client all --yes` | Claude 的 project/local/user scope、Codex/DSH 配置 |
| 项目索引 | `cppgraph uninit --project ... --yes` | `.cppgraph/`（DB + config + 生成的 compile DB） |
| Python 包 | `pip uninstall -y cppgraph` | 包、`cppgraph` 命令；单文件 wheel 还会移除内置 `clang` |
| 工具目录 | `rmdir /s /q ...` | scripts、docs、向导、日志 |
| libclang | `pip uninstall -y libclang` | 仅当单独安装过，且无其他工具使用 |

---

## 6. 常见问题

| 现象 | 处理 |
|---|---|
| `No module named cppgraph` | 用安装过它的 Python；`pip install -e C:\Tools\CodeReview` 或重新装 wheel |
| `cppgraph` 不是内部命令 | 把 Python 的 `Scripts` 加 PATH，或用 `python -m cppgraph` |
| `libclang` 加载失败 | 单文件 wheel 应自带；源码安装需 `pip install libclang`，或设置 `LIBCLANG_PATH` |
| `NUL bytes` 非 0 | 当前 python 没有解密权限；换被放行的 python.exe |
| `TranslationUnitLoadError` | 检查 `--compile-db`、target/sysroot；先 `cppgraph check`/`doctor --sample` |
| Xilinx `stdint.h` not found | 更新到最新 `compdb.py`（GCC include 顺序修复）；仍不行就提供 `g++ -v` 的 include 搜索路径 |
| 索引很慢/被中断 | 新索引默认 standard。可用 `cppgraph index --jobs 2 --memory-limit 4G --log` 恢复，查看项目下的 `.cppgraph/index.log`。连续约 10 秒没有新进度时会显示等待时长。 |
| `cycles` 返回 1 | 有循环 include，属正常；CI 可据此拦截 |
| `affected` 没找到测试 | 测试路径是启发式（`tests/`、`test_*`、`*_test`）；可先用 dependents/TU 结果 |
| 客户端看不到工具 | 重新 `cppgraph install --client ...`；重启客户端；确认 Python 路径和 DB 路径 |
| 升级后 AI 仍看到旧行为 | 已运行的 MCP 进程不会热更新。升级包后重启 Claude/Codex/dsh；`cppgraph status` 应显示 `cppgraph: 0.5.3`，边类型取决于项目；`cppgraph index` 会自动全量重建（extraction 版本变化，如 13→14） |
| 多台 Python/虚拟环境 | 用 `python -c "import sys; print(sys.executable)"` 找到实际环境，在那边装/卸 |
| wheel 安装被拒（平台） | 单文件 wheel 是 `win_amd64`；Linux/macOS 需在对应平台构建 |
| 需要双击向导但只有 wheel | wheel 不含 `scripts/`；复制整个 `CodeReview` 目录并用方式 B |

---

## 7. 附录

### 7.1 完整命令

```text
init uninit index check status files search show
callers callees tree path impact implementations affected cycles unresolved
context mcp watch keil doctor sources references ast declarations type-definition type-hierarchy agent install uninstall version
```

### 7.2 `.cppgraph/config.json`

`cppgraph init` 生成：

```json
{
  "project": "D:\\proj",
  "compile_db": "D:\\proj\\build\\compile_commands.json",
  "db_path": "D:\\proj\\.cppgraph\\graph.db",
  "excludes": [],
  "max_file_mb": 2.0,
  "jobs": 0,
  "source_encoding": "",
  "sample": "D:\\proj\\src\\a.cpp",
  "version": "0.5.3"
}
```

修改后重新 `cppgraph index` 即可；或用 `cppgraph init --force` 重写。

### 7.3 构建单文件 wheel

以下示例使用专用的空目录。打包脚本会清理指定输出目录内已有的 cppgraph wheel。保留旧版本时，请按 [开发指南](DEVELOPMENT.md) 为每次构建创建新目录。

```cmd
cd /d "D:\Development\dev App\CodeReview"
python -m pip install libclang
python scripts\build_bundled_wheel.py --stage build/package-0.5.3 --dist build/out-0.5.3
```

产物：

```text
build\out-0.5.3\cppgraph-0.5.3-py3-none-win_amd64.whl
```

安装后 `libclang_version()` 显示 `libclang (bundled)`。

### 7.4 安全模型

- 所有源码读取在 `python.exe` 进程内；`libclang.dll` 同进程加载；
- 默认不运行编译数据库中的程序。外部 GCC 探测需显式指定可信路径。
- 源码片段按需读取。索引、检查点和日志可能含路径、签名、表达式与诊断。
- 索引库放项目内，受 DLP 保护；不要复制到普通盘或提交 Git。

---

## 一句话流程

```cmd
:: 安装（单文件 wheel）
python -m pip install cppgraph-0.5.3-py3-none-win_amd64.whl

:: 初始化 + 索引
cd /d D:\proj
cppgraph init --compile-db D:\proj\build --index --jobs 4  :: 或 --auto
cppgraph check

:: 使用
cppgraph path A B
cppgraph callers X

:: 接入 AI
cppgraph agent --local        :: 或 --global

:: 卸载
cppgraph uninstall --client all --yes
cppgraph uninit --project D:\proj --yes
python -m pip uninstall -y cppgraph
rmdir /s /q C:\Tools\CodeReview
```
