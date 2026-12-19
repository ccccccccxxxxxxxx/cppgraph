# cppgraph

在 **Python 工作进程内**用 libclang 构建 C/C++ 调用图，并通过标准 MCP（stdio）提供给
**Claude Code、Codex、DeepSeek Harness**。为“只有 Python 等进程被 DLP 透明解密”的
环境设计。默认解析不执行编译数据库里的命令，不生成明文源码副本。显式指定 `--gcc-driver` 时会启动可信 GCC 探测编译环境。

## 为什么不用 CodeGraph / graphify

- CodeGraph 是 Node 程序，在只放行 `python.exe` 的加密环境里读到的是密文。
- graphify 是 Python 程序，能读加密代码，证明「Python 进程内解析 + MCP」可行；但它的
  C++ 解析是词法级的（`cpp_resolution.py` 自述：dependent types、alias templates、
  transitive using、template specializations 都不解析），调用链精度不够。
- 本项目用 `compile_commands.json` + libclang：符号用 **USR** 跨 TU 对齐，重载、命名空间、
  虚函数、跨文件调用都由 Clang 语义分析给出。

## 文档

开发者与 AI 接手项目请先读 [开发约定](AGENTS.md) 和 [交接入口](docs/HANDOFF.md)。

- **[从安装到卸载的使用教程（docs/TUTORIAL.md）](docs/TUTORIAL.md)** — 单文件 wheel / 源码目录安装、
  初始化、查询、MCP 接入、交互式向导、完整卸载流程、常见问题。
- **[完整使用教程（docs/USAGE.md）](docs/USAGE.md)** — 安装、compile_commands、索引、
  查询命令详解、三客户端接入、加密机部署清单、排错、性能与安全。

## 能力

| 工具 | 作用 |
|---|---|
| `cppgraph_search` | 按名字搜索符号 |
| `cppgraph_node` | 符号定义、签名、直接上下游；`file` 参数可读文件行号+依赖者 |
| `cppgraph_callers` | 谁调用了它（上游，含虚函数族） |
| `cppgraph_callees` | 它调用了谁（下游） |
| `cppgraph_call_tree` | 紧凑调用树（上游或下游） |
| `cppgraph_path` | 两点间逐跳调用路径 |
| `cppgraph_impact` | 改动影响面：调用者、虚函数改写者、头文件重编 TU |
| `cppgraph_context` | 给 AI 的 token 预算上下文包（源码片段 + 调用关系） |
| `cppgraph_implementations` | 派生/实现某类的类型，或虚函数改写者 |
| `cppgraph_affected` | 改文件影响的测试/依赖/TU（include 图 + 测试路径启发式） |
| `cppgraph_cycles` | 头文件循环包含 |
| `cppgraph_unresolved` | 列出无法解析目标的调用点（file:line + TU），审计用 |
| `cppgraph_references` | 查找符号（函数、字段、变量、类型）在哪些地方被引用，类似 IDE 的 Find All References |
| `cppgraph_ast` | 按需解析并查询 Clang AST：符号、文件、源码行，返回有深度/节点上限的 cursor 树 |
| `cppgraph_declarations` | 查看符号的声明/原型位置和定义位置 |
| `cppgraph_type_definition` | 根据变量/字段/参数等的声明类型查找类型定义位置 |
| `cppgraph_type_hierarchy` | 查看类/结构体的基类和派生类型层次 |
| `cppgraph_help` | 按命令或专题查询双语帮助，例如 `{"topic":"index","language":"cn"}` |
| `cppgraph_status` | 索引状态、所选源文件覆盖率、无错误解析率及待同步文件 |
| `cppgraph_diagnostics` | 按文件、函数所属翻译单元、严重程度、消息或来源查询诊断 |

CLI 的 `show` 对应 `cppgraph_node`，`tree` 对应 `cppgraph_call_tree`。多目标用法见 [构建目标与 GCC](docs/BUILD-TARGETS.md)。

> 单个函数的上下游用 `cppgraph_callers` / `cppgraph_callees` / `cppgraph_call_tree`；
> `cppgraph_path` 需要 **from + to**，用于 A→B 链路。叶子函数的下游为空是正常结果。
>
> 显示层说明：回调/RTOS 任务入口显示为 `[registered]`；只有声明没有定义的符号标
> `[decl]` 并提示检查 compile DB；`call_tree` 受 `--max-nodes` / `--max-children`
> 限制，截断会明确写出“not exhaustive”，完整下游请用 `cppgraph_callees --depth N`。
> 无法解析的调用用 `cppgraph unresolved` 审计。
> 用 `cppgraph unresolved --category external --group-by function` 汇总外部调用。
> 用 `cppgraph diagnostics --function main` 检查相关翻译单元的诊断。
> 诊断默认只显示项目问题；工具链头/编译器内建导致的诊断以告警计数，用 `cppgraph diagnostics --origin toolchain` 展开。
> 找字段、全局/局部变量、函数或类型的全部引用：`cppgraph references A::member`（MCP 工具 `cppgraph_references`），返回 file:line 和源码上下文。
> 这是语义引用位置查询，不是变量数据流分析；同名符号可用限定名、签名或 id 消歧。
> 查 Clang AST：`cppgraph ast bump`、`cppgraph ast --file path/to/file.cpp --line 20`，或 MCP `cppgraph_ast`；按需用 libclang 重解析一个编译单元，只读。
> 查声明/原型用 `cppgraph declarations SYMBOL`；查声明类型的定义用 `cppgraph type-definition SYMBOL`；查基类/派生类型层次用 `cppgraph type-hierarchy CLASS`。局部变量的声明/类型定义也可通过已索引引用回查。
> `cppgraph_path` 也会遍历 `[registered]` 边（与 callers/call_tree/impact 一致），
> 因此“任务入口 → 业务函数”的链路可以直接查；输出会标 `[registered]`。

## 安装

```bash
python -m pip install libclang
# 可选：把本项目安装成命令
python -m pip install -e .
```

### 单文件 wheel（内置 libclang，Windows x64）

如果不想在新电脑上单独装 libclang，可以构建一个**内置 clang 绑定 + libclang.dll** 的 wheel：

脚本会清理指定的 stage 和输出目录中的旧 cppgraph wheel。以下示例使用全新的专用目录，重复构建时请改用 [开发指南](docs/DEVELOPMENT.md) 中的独立目录命令。

```cmd
python -m pip install libclang
python scripts/build_bundled_wheel.py --stage build/package-0.5.3 --dist build/out-0.5.3
:: 产物: build\out-0.5.3\cppgraph-0.5.3-py3-none-win_amd64.whl（约 26 MB）
```

新电脑只需要：

```cmd
python -m pip install cppgraph-0.5.3-py3-none-win_amd64.whl
cppgraph -h
```

- 不需要再装 libclang；wheel 内含 `clang` 绑定和 `libclang 18.1.1` DLL；
- 仅 **Windows x64 + Python 3.11+**；Linux/macOS 需在对应平台重新构建；
- 如果机器上已装 `libclang` PyPI 包，建议先 `pip uninstall -y libclang`，避免顶层 `clang` 包冲突；
- wheel 只含库/CLI/MCP，不含 `scripts/`、`一键配置.cmd`、`docs/`；需要向导就复制整个目录；
- `LICENSE` + `LICENSE-libclang`（LLVM）随 wheel 一起分发。

MCP 服务是**零依赖**的标准 stdio JSON-RPC 实现，不需要 `mcp` 包。
（`mcp` 2.x 改了 FastMCP API；内置实现更可控，也方便离线部署。）

加密机上请使用**被 DLP 放行的那个 python.exe**（与运行 graphify 的解释器相同最稳）。

## 项目内命令（graphify 风格）

安装后（`pip install -e .`）在**项目根目录**直接用。命令格式：

```text
cppgraph <子命令> [选项] [位置参数]
```


```cmd
cd /d D:\proj

cppgraph init --compile-db D:\proj\build   :: 或 --keil / --auto
cppgraph check
cppgraph index
cppgraph status
cppgraph agent --local        :: 当前项目
cppgraph agent --global       :: 全局（固定 DB）

:: 补充主 compile DB 之外的源码
cppgraph sources add --name foo --source-dir "libs/foo/src" --include "libs/foo/include"
cppgraph sources list
cppgraph index
```

`init` 会写 `<project>\.cppgraph\config.json`（compile DB、索引路径、exclude、jobs、sample）；
`check` / `index` / `status` / `agent` / `install` 会自动读取它，不需要每次再带参数。

- 编译库在项目外：`cppgraph init --compile-db "D:\trunk\cmake\build"`（目录或 JSON 均可）；
- Keil 工程：`cppgraph init --keil`；
- 不知道编译库在哪：`cppgraph init --auto --index`，自动搜索 `compile_commands.json` / `.uvprojx`，多个会提示选择；
- 重新初始化：`cppgraph init --force`；
- 找不到 `cppgraph` 命令：把 `<Python>\Scripts` 加进 PATH，或改用
  `python -m cppgraph ...`。

### MCP 配置 scope：agent --local / --global

```cmd
cd /d D:\proj

cppgraph agent --local --print   :: 预览
cppgraph agent --local           :: 交互式选择客户端
cppgraph agent --global          :: 全局（固定 DB）
cppgraph agent --local --client claude
cppgraph agent --local --client all
```

`cppgraph agent` 不再默认注册所有客户端，而是显示二级菜单：

```text
1. Claude Code
2. Codex
3. DeepSeek Harness
4. 全部
0. 取消
```

可多选，例如 `1,3`。非交互环境必须显式传 `--client claude|codex|dsh|all`。

- `--local` 下 Claude 使用项目私有配置，Codex 从客户端工作目录查找项目。
  DSH 的用户级条目显式指定当前项目的数据库绝对路径。切换项目时请在新项目下重新执行 `cppgraph agent --client dsh`。
- `--global`：Claude 使用 **user scope**；Codex/DSH 写显式固定 DB。适合一台机器只分析
  一个项目。
- `cppgraph install` 仍然保留：Claude 写项目 `.mcp.json`（project scope），Codex/DSH
  写固定 DB。两种方式选一种，别同时配。

### CLI 命令速查

直接运行 `cppgraph` 查看命令分组，使用 `cppgraph help path` 或 `cppgraph sources add -h` 查看详细参数。

| 任务 | 示例 |
|---|---|
| 增量索引并记录日志 | `cppgraph index -j 4 --log` |
| 查找符号 | `cppgraph search main -n 10` |
| 查看定义与调用关系 | `cppgraph show main` |
| 查看文件 | `cppgraph show --file src/main.c --start 1 --end 80` |
| 生成上下文 | `cppgraph context motor control` |
| 查看上游调用 | `cppgraph callers send_data -d 2` |
| 管理补充源码 | `cppgraph sources list` |

旧命令 `sync`、`query`、`explore`、`node`、`extra` 已移除，分别使用 `index`、`search`、`context`、`show`、`sources`。MCP 工具名称不变。

还没做的：`daemon`、`unlock`、`telemetry`、`upgrade`，以及更多客户端的 `install`。

## 快速开始

```bash
# 0) 环境/解密/解析自检（sample 指向加密区里的一个真实源文件）
python -m cppgraph doctor --project D:\proj ^
  --sample D:\proj\src\a.cpp --compile-db D:\proj\build

# 1) 建索引（compile-db 可以是目录或 compile_commands.json）
python -m cppgraph index --project D:\proj --compile-db D:\proj\build --jobs 4

# 2) 查询
python -m cppgraph status --project D:\proj
python -m cppgraph search Scope_Init --project D:\proj
python -m cppgraph callers Scope_Init --project D:\proj
python -m cppgraph callees Derived::f --project D:\proj
python -m cppgraph path main HAL_NVIC_EnableIRQ --project D:\proj
python -m cppgraph impact Scope_TimerTick --project D:\proj
python -m cppgraph context "scope initialization" --project D:\proj
```

新建索引时，CLI 默认使用 `standard`，包含调用图、重载证据、函数指针候选和引用索引。
只需要符号和调用图时可选 `basic`。模式保存在各自的数据库中，切换模式会重建索引。
原 `full` 变量数据流模式已移除；旧索引下一次 `cppgraph index` 会按 `standard` 重建。

```powershell
cppgraph index --mode standard --memory-limit 8G --timeout 600 --log
```

解析与写入并行进行。成功解析的单元在数据库旁的 `.resume` 目录中暂存。
中断后重新运行相同命令可复用仍有效的结果，`--force` 会忽略检查点。
内存参数是进程组的软预算。单个大文件的原生解析可能短时超过预算。

索引默认写到 `<project>/.cppgraph/graph.db`，目录内自带 `.gitignore`。
增量：`.cpp` 变更只重解析该 TU；头文件变更会重解析所有（递归）包含它的 TU。

`index` 默认显示扫描、解析和写库进度。每个阶段单独计数，
连续约 10 秒没有进展时显示当前阶段和等待时长。写库达到 100% 后还会合并符号并提交事务，
以最后的 `indexed` 摘要为准。

```powershell
cppgraph index --log                         # 追加到项目的 .cppgraph/index.log
cppgraph index --jobs 4 --log logs/build.log # 自定义日志路径
cppgraph index --quiet --log                  # 终端只显示摘要，日志照常记录
cppgraph help --cn                           # 中文命令总览
cppgraph help index --cn                     # 索引选项和示例
cppgraph help performance --cn               # 并发、内存、超时和日志
cppgraph help recovery --cn                  # 增量更新和断点恢复
cppgraph help sources add --cn               # 嵌套命令也支持中文
```

升级后第一次执行 `index` 会重建旧索引，以记录每个编译单元提供的符号。
移除源文件或编译条目会清理对应的定义。其他文件仍引用的头文件声明会保留为 `[decl]`。
有效的空编译库 `[]` 会移除该库的全部条目。主编译库读取失败或条目格式错误时，更新会中止并保留原索引。

`index` 汇报本次解析结果，`cppgraph status` 和 MCP 的 `cppgraph_status` 展示整个索引的状态和诊断样例。
`partial` 表示解析有错误但仍提取到了符号，查询可能不完整。
`failed` 表示解析失败，已有结果会保留，下次同步会重试。
已索引的头文件被删除后，若解析结果为 `partial`，恢复该头文件会在下次同步时触发重试。
首次建库时就缺失的头文件没有历史依赖记录，补齐后可用 `cppgraph index --force` 重新解析。

### Keil 工程（.uvprojx）

没有 CMake 的 Keil 工程可以先从 `.uvprojx` 生成编译库：

```cmd
python -m cppgraph keil --project D:\proj
python -m cppgraph index --project D:\proj ^
  --compile-db D:\proj\.cppgraph\compile_commands.json

:: 或一键（生成编译库 + doctor + 索引 + MCP 自测）
scripts\setup.cmd -Project D:\proj -Keil -Clients print
```

生成器会读取 target 的 include/define/源文件列表，自动处理：
保留工程定义的宏（含 `__CC_ARM`）、添加 `--target=arm-none-eabi` 和 ARM GCC sysroot 头路径、
以及 Keil include 列表遗漏的头文件目录兜底。UTF-16 BOM 源码会被自动转成 UTF-8
交给 libclang（文件路径/行号保持不变）。

GBK / GB18030 工程：

```cmd
cppgraph init --source-encoding gbk --index --jobs 4
:: 或已有项目，写入配置后后续 index 自动沿用
cppgraph index --source-encoding gbk --jobs 4
```

UTF-8 文件会优先按 UTF-8 解析，不会被 GBK 误转码；只有非法 UTF-8 的旧编码文件才转码。

### 交互式向导（推荐给非技术同事）

双击根目录的 `一键配置.cmd`，或把项目文件夹拖到它上面，按提示回答 6 个问题：

1. 项目目录
2. Python（自动找，直接回车即可）
3. 编译信息（自动识别 Keil `.uvprojx` / CMake / 已有 `compile_commands.json`）
4. 建索引（快速更新 / 全部重建 / 跳过）
5. 客户端（默认只打印；选择 2/3/4/5 才写入 Claude/Codex/DSH）
6. 确认后执行

默认**不修改任何客户端**；日志写在工具目录的 `wizard-log-*.txt`。
高级/自动化：`powershell -File scripts\wizard.ps1 -Project D:\proj -Defaults`
（`-Defaults` 用默认答案：已有编译信息、快速更新、只打印、不暂停）。

### 一键脚本（Windows）

把「装依赖 → 找 compile_commands → doctor 自检 → 建索引 → MCP 自测 → 写客户端配置」
收敛成一个脚本：

```cmd
:: 只打印三客户端配置（默认，不写任何配置）
scripts\setup.cmd -Project D:\proj -Clients print

:: 真正写入 Claude/Codex/DSH 配置（-Yes 跳过确认）
scripts\setup.cmd -Project D:\proj -Clients all -Yes

:: 先看会执行哪些命令，不做任何修改
scripts\setup.cmd -Project D:\proj -DryRun

:: 指定被 DLP 放行的 Python / 离线 wheels / 没有 compile DB 时用 CMake 生成
scripts\setup.cmd -Project D:\proj -Python "C:\path\python.exe" ^
  -Wheels .\wheels -GenerateCompileDb

:: Keil 工程：从 .uvprojx 生成编译库后继续
scripts\setup.cmd -Project D:\proj -Keil -Clients print
```

默认 `-Clients print`；写入配置需显式指定 `claude`/`codex`/`dsh`/`all`（加 `-Yes` 跳过确认）。
索引路径默认 `<project>\.cppgraph\graph.db`，自定义用 `-IndexDb`。完整参数见
[使用教程 14 节](docs/USAGE.md#14-一键脚本)。

## 接入三个客户端

统一入口：

```bash
# 只打印配置，不写文件
python -m cppgraph install --client print --project D:\proj

# 自动写入已检测到的客户端
python -m cppgraph install --client all --project D:\proj

# 单个客户端
python -m cppgraph install --client claude --project D:\proj
python -m cppgraph install --client codex  --project D:\proj
python -m cppgraph install --client dsh    --project D:\proj
```

### Claude Code

写入 `<project>/.mcp.json`：

```json
{
  "mcpServers": {
    "cppgraph": {
      "type": "stdio",
      "command": "<被放行的 python.exe>",
      "args": ["-m", "cppgraph.mcp_server", "--db", "<project>/.cppgraph/graph.db"]
    }
  }
}
```

或：`claude mcp add --transport stdio cppgraph -- <python> -m cppgraph.mcp_server --db <db>`。

### Codex

```bash
codex mcp add cppgraph -- <python> -m cppgraph.mcp_server --db <db>
```

等价于 `~/.codex/config.toml`：

```toml
[mcp_servers.cppgraph]
command = "<python>"
args = ["-m", "cppgraph.mcp_server", "--db", "<db>"]
```

### DeepSeek Harness (`dsh`)

写入 `$DSH_HOME/cordis.patch.yml`（默认 `~/.dsh`），并可选在 `$DSH_HOME/AGENTS.md`
追加使用说明：

```yaml
- insert:
    - id: mcp-cppgraph
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: cppgraph
        transport: stdio
        command: "<python>"
        args: ["-m", "cppgraph.mcp_server", "--db", "<db>"]
```

前置条件：该 dsh profile 需已安装插件
`dsh plugin --profile <name> add @deepseek-ai/dsh-mcp-client`。

> 客户端本身不需要解密权限：它只通过 stdio 收发 JSON，真正读文件的是 MCP 服务进程
> （`python.exe`）。

## 加密机部署

1. 把整个 `CodeReview` 目录复制到加密机（文件夹被 DLP 加密不影响 Python 读取）。
2. 确认 Python 能读到明文：
   ```bash
   python -m cppgraph doctor --project <repo> --sample <repo>/src/a.cpp --compile-db <repo>/build
   ```
   检查：`NUL bytes: 0`、`parse: OK`、`libclang load: OK`。
3. 依赖离线安装（如不能联网）：
   ```bash
   # 开发机
   python -m pip download -d wheels libclang
   # 加密机
   python -m pip install --no-index --find-links wheels libclang
   ```
4. 建索引 → `install --client all` → 重启客户端。
5. 索引库放在项目内受保护目录，**不要写 `%TEMP%`**。

## 实现要点

- **compile_commands.json 自己解析**：支持 `command` 字符串与 `arguments` 数组；Windows
  引号/反斜杠；MSVC（`/I`、`/D`、`/std:`、`/EHsc`、`/GR`）与 GCC/Clang 参数归一化。
- **Keil 工程**：`cppgraph keil` 从 `.uvprojx` 生成编译库（include/define/源文件），
  保留工程宏、注入 ARM GCC sysroot、对 Keil include 列表遗漏的头目录做兜底。
- **源码编码**：UTF-8 默认；GBK / GB18030 用 `--source-encoding gbk` 或项目配置启用；
  UTF-16 BOM 源码（Keil 常见）自动转 UTF-8 后通过 `unsaved_files` 交给 libclang，
  路径与行号保持不变。
- **大项目稳定性**：配置旧编码时仍优先按 UTF-8 解析；只有非法 UTF-8 文件才转码；
  单文件继续受 `--max-file-mb` 限制；解码失败只影响该 TU，不中断全局索引。
- **交叉编译**：从编译器名或 `--target=` 推导 triple（如 `arm-none-eabi-g++` →
  `arm-none-eabi`），并注入 GCC sysroot 头目录（CMake 的 compile DB 通常不包含它们）。
- **USR 主键**：`get_usr()` 在声明/定义、跨 TU、重载之间稳定；无需自己写名字解析。
- **边**：`calls`（`referenced`）、`inherits`（`CXX_BASE_SPECIFIER`）、`includes`
  （`tu.get_includes()`）；`overrides` 在查询层按“类层次 + 同名虚函数”推断并标注。
- **过滤**：只索引项目内文件；不递归系统/第三方头；单文件大小上限；跳过含 NUL 的密文
  （UTF-16 BOM 源码除外，会先转 UTF-8）。
- **并行/增量**：`ProcessPoolExecutor`（worker 也是 `python.exe`），主进程单写 SQLite；
  `node_tu`/`edges.tu` 支持按 TU 替换；`includes` 递归 CTE 找头文件依赖。
- **MCP**：内置 stdio JSON-RPC（newline-delimited），实现 `initialize`、`tools/list`、
  `tools/call`、`ping`；无第三方依赖。
- **补充源码集**：`cppgraph sources add` 可把主 compile DB 之外的源码纳入索引；
  支持精确额外 compile DB、显式 profile、主工程模板、每套独立 include/define/macro；
  项目外目录需 `--allow-external`；`status`/`files` 标记额外 TU。

## 已知限制

- 用 `cppgraph unresolved --category indirect` 查看间接调用候选、置信度和来源位置。
  候选不会写入直接调用图。更新后运行 `cppgraph index` 重新提取旧索引。
- UCOS/FreeRTOS 的 `OSTaskCreate`/`xTaskCreate` 通过函数指针传任务入口，静态图不会自动把
  `main` 连到任务函数；请从任务函数本身查询（如 `path MainTask GUI_Init`）。
- 模板特化/实例：按 USR 去重，准确性取决于 Clang；复杂模板可能多记/少记。
- **虚函数**：PyPI 的 libclang 绑定未暴露 `clang_getOverriddenCursors`，本项目用
  “显式继承关系 + 同名虚函数”推断，输出标 `[virtual]`；同名非虚重载可能被过度包含。
- ARM GCC 的 CMSIS 头会用到 Clang 不认识的 GCC 内建函数，产生诊断；`PARSE_INCOMPLETE`
  仍能生成有效 AST。真实工程请以实际诊断数为准。
- 不是编译器：不做代码生成/完整类型检查；超大仓库建议用 `--exclude` 排除第三方。

## 安全模型

- Python 工作进程在进程内加载 libclang。仅在显式使用 `--gcc-driver` 时进行外部 GCC 探测。
- 源码片段按需读取。数据库、检查点及日志可能包含路径、符号、表达式和诊断，按项目敏感数据处理。
- 失败的 TU 可能沿用旧图，查询前核对 `status` 与 `diagnostics`。

## 测试

```bash
python -m pytest -q --basetemp .pytest-tmp
```

覆盖：compile DB 归一化（MSVC/ARM GCC/arguments）、跨 TU 调用、虚函数族、调用路径、
增量（头文件/源文件）、GBK 源码片段、MCP 握手与 `tools/call`。

本机实测：`STM32F407_LED` 26 个 TU（ARM GCC 14.3.1、`-std=gnu++17`）索引耗时约
2.8 秒，1577 节点 / 897 条调用边；`main → Scope_Init → TimerInit → HAL_NVIC_EnableIRQ`
路径可完整还原。
