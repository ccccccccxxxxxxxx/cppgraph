# cppgraph 使用教程

[0.5.0 多构建目标、GCC 探测与性能验证](BUILD-TARGETS.md) · [开发交接](HANDOFF.md)

面向 **“代码在 DLP 加密环境里、只有 python.exe 能透明解密”** 的 C/C++ 工程：
在 Python 进程内用 libclang 建调用图，再通过标准 MCP 把“谁调用了谁、完整调用路径、
改动影响面”提供给 Claude Code / Codex / DeepSeek Harness。

> 本文假设你拿到的是 `D:\Development\dev App\CodeReview` 这个目录。
> 所有命令都用**加密机上被放行的那个 `python.exe`** 执行。

---

## 0. 快速开始（最短路径）

```cmd
:: 1. 安装 libclang（MCP 服务本身零依赖，不需要 mcp 包）
python -m pip install libclang

:: 2. 自检：读明文 + 加载 libclang + 解析真实文件 + 索引目录可写
python -m cppgraph doctor --project D:\proj ^
  --sample D:\proj\src\a.cpp --compile-db D:\proj\build

:: 3. 建索引
python -m cppgraph index --project D:\proj --compile-db D:\proj\build --jobs 4

:: 4. 查询
python -m cppgraph status --project D:\proj
python -m cppgraph callers SomeFunction --project D:\proj
python -m cppgraph path main SomeFunction --project D:\proj

:: 5. 接入客户端（默认不写项目 DB 路径；MCP 会从 workspace root / projectPath 动态选择项目）
python -m cppgraph mcp reload
```

重启客户端后，AI 侧就能调用 `cppgraph_*` 工具。

### 0.1 一键脚本（Windows，推荐先跑）

```cmd
:: 只打印三客户端配置（默认，不写任何配置）
scripts\setup.cmd -Project D:\proj -Clients print

:: 真正写入 Claude/Codex/DSH 配置（-Yes 跳过确认）
scripts\setup.cmd -Project D:\proj -Clients all -Yes

:: 先看会执行哪些命令（不做任何修改）
scripts\setup.cmd -Project D:\proj -DryRun

:: 指定被 DLP 放行的 Python、离线 wheels、让 CMake 生成 compile DB
scripts\setup.cmd -Project D:\proj -Python "C:\path\python.exe" ^
  -Wheels .\wheels -GenerateCompileDb
```

脚本会依次：解析 compile_commands → 选一个真实源文件做解密/解析自检 → 检查并按需安装
libclang 与 cppgraph → `doctor` → `index` → `status` → MCP stdio 自测 →（可选）写客户端配置。
参数说明见本文最后「14. 一键脚本」。

### 0.2 交互式向导（推荐给非技术同事）

双击根目录的 `一键配置.cmd`，或把项目文件夹拖到它上面。向导会依次问：

项目目录 → Python → 编译信息（Keil/CMake/已有 JSON）→ 索引 → 客户端 → 确认。

- 默认只**打印**配置，不修改任何客户端；
- 选 2/3/4/5 才会写入 Claude/Codex/DSH；
- 日志写在工具目录的 `wizard-log-*.txt`；
- 高级/自动化：`powershell -File scripts\wizard.ps1 -Project D:\proj -Defaults`
  （用默认答案：已有编译信息、快速更新、只打印、不暂停）。

完整说明见本文最后「15. 交互式配置向导」。

### 0.3 项目内命令（graphify 风格）

命令格式：`cppgraph <子命令> [选项] [位置参数]`。例如 `cppgraph path main send_data --max-depth 10`
中，`path` 是子命令，`main send_data` 是位置参数，`--max-depth` 是选项。




安装后（`pip install -e .`），在**项目根目录**直接用：

```cmd
cd /d D:\proj

cppgraph init --compile-db D:\proj\build   :: 或 --keil / --auto
cppgraph check
cppgraph index
cppgraph status
cppgraph mcp reload
```

`init` 写 `<project>\.cppgraph\config.json`：

```json
{
  "project": "D:\\proj",
  "compile_db": "D:\\proj\\build\\compile_commands.json",
  "db_path": "D:\\proj\\.cppgraph\\graph.db",
  "excludes": [],
  "max_file_mb": 2.0,
  "jobs": 0,
  "source_encoding": "",
  "sample": "D:\\proj\\src\\a.cpp"
}
```

后续 `check` / `index` / `status` 自动读取它，不再需要每次带参数。
`index` / `check` / `status` / `search` / `path` 等也可以从子目录运行：会向上找到
`.cppgraph\config.json`。

常用：

```cmd
:: 编译库在项目外（目录或 JSON 文件都行）
cppgraph init --compile-db "D:\trunk\cmake\build"

:: Keil 工程
cppgraph init --keil

:: 重新初始化（例如换了编译库/目标）
cppgraph init --force --compile-db "D:\trunk\cmake\build"

:: 覆盖配置并指定 exclude / jobs
cppgraph init --force --exclude "Drivers/*" --jobs 4

:: 不知道编译库在哪：自动搜索 compile_commands.json / .uvprojx
cppgraph init --auto --index
```

如果提示 `'cppgraph' 不是内部或外部命令`：

```cmd
:: 看 Python 的 Scripts 目录
where cppgraph

:: 把 Scripts 加到用户 PATH（路径按你的 Python 调整），然后新开 cmd
setx PATH "%PATH%;C:\Users\<user>\AppData\Local\Programs\Python\Python313\Scripts"
```

或者不改 PATH，直接用：

```cmd
python -m cppgraph init --compile-db "D:\proj\build"
python -m cppgraph check
python -m cppgraph index
```

---

## 1. 前置条件

| 条件 | 说明 |
|---|---|
| Python | ≥ 3.11（开发机验证了 3.15；加密机通常 3.11–3.14） |
| libclang | `pip install libclang`，或系统 LLVM 的 `libclang.dll` |
| `compile_commands.json` | CMake 导出；索引器只按编译库解析 |
| 解密权限 | 运行命令的 `python.exe` 必须能在加密区读到明文 |
| 磁盘 | 索引库约等于源码规模的几十分之一；建议放在项目内 |

索引器**不需要** clang.exe、cmake、git、ripgrep；MCP 服务也**不需要** `mcp` 包。

---

## 2. 安装

### 2.1 普通环境

```cmd
cd /d "D:\Development\dev App\CodeReview"
python -m pip install libclang
```

`python -m cppgraph ...` 不需要安装本项目本身。若想要 `cppgraph` 命令：

```cmd
python -m pip install -e .
cppgraph --version
```

> 在加密机上建议坚持用 `python.exe -m cppgraph ...`，避免 PATH 解析到
> Windows Store 的 `python.exe` 别名或其他未授权解释器。

### 2.2 加密机 / 离线安装

1. 确认**哪个 python.exe 被 DLP 放行**。最稳的是运行 graphify 的那个解释器：
   ```cmd
   where python
   python -c "import sys; print(sys.executable)"
   ```
2. 开发机下载 wheel：
   ```cmd
   python -m pip download -d wheels libclang
   ```
3. 把 `wheels` 目录和整个 `CodeReview` 目录复制到加密机，安装：
   ```cmd
   python -m pip install --no-index --find-links wheels libclang
   ```
4. 用完整路径验证：
   ```cmd
   "C:\path\to\whitelisted\python.exe" -m cppgraph --version
   ```

### 2.4 单文件 wheel（内置 libclang，Windows x64）

开发机（先装 libclang，用于复制原生库和绑定）：

脚本要求指定的 stage 尚未创建，输出目录内不能已有同版本的 cppgraph wheel。以下示例使用全新的专用目录，重复构建时请改用 [开发指南](DEVELOPMENT.md) 中的独立目录命令。

```cmd
python -m pip install libclang
python scripts/build_bundled_wheel.py --stage build/package-0.6.0 --dist build/out-0.6.0
:: build\out-0.6.0\cppgraph-0.6.0-py3-none-win_amd64.whl（约 26 MB）
```

新电脑：

```cmd
python -m pip install cppgraph-0.6.0-py3-none-win_amd64.whl
cppgraph -h
```

- 不再需要 `pip install libclang`；
- wheel 内含 `clang/*` 绑定和 `clang/native/libclang.dll`；
- 仅 Windows x64 + Python 3.11+；Linux/macOS 在对应平台重新构建；
- 如果机器已有 `libclang`，先 `pip uninstall -y libclang` 避免冲突；
- wheel 不含 `scripts/`、`一键配置.cmd`、`docs/`；需要向导就复制整个目录；
- 许可证：MIT + LLVM（随 wheel）。

### 2.3 自定义 libclang

如果不想用 pip 的 libclang，可指向系统 LLVM：

```cmd
set LIBCLANG_PATH=C:\Program Files\LLVM\bin\libclang.dll
python -m cppgraph doctor --project D:\proj
```

---

## 3. 生成 compile_commands.json

### 3.1 CMake

```cmd
cmake -S D:\proj -B D:\proj\build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
```

之后 `--compile-db` 既可以给目录，也可以给 JSON 文件：

```cmd
--compile-db D:\proj\build
--compile-db D:\proj\build\compile_commands.json
```

不传 `--compile-db` 时，索引器会自动找：

- `<project>/compile_commands.json`
- `<project>/build/compile_commands.json`
- `<project>/build/*/compile_commands.json`
- `<project>/cmake-build-*/compile_commands.json`
- `<project>/out/*/compile_commands.json`

### 3.2 索引器会自动处理的编译参数

- **GCC/Clang**：`-I`、`-isystem`、`-D`、`-U`、`-include`、`-std=gnu++17`、`-fno-rtti`、
  `-fno-exceptions`、`-mcpu`/`-mfpu`/`-mthumb` 等原样保留。
- **MSVC**：`/I`→`-I`、`/D`→`-D`、`/std:c++NN`→`-std=c++NN`、`/EHsc`→`-fexceptions`、
  `/GR`→`-frtti`；其余代码生成/链接选项丢弃。
- **交叉编译**：从编译器名推导 `--target`（`arm-none-eabi-g++` → `arm-none-eabi`），
  并注入 GCC sysroot 头目录（CMake 的 compile DB 通常不包含它们）。
- **源文件参数**：编译命令末尾的 `-c xxx.cpp` 会被移除，避免 libclang 把它当成第二个输入。

如果 `compile_commands.json` 里出现 `@response` 文件或无法识别的参数，`doctor` 和
`status` 会给出提示；必要时先在构建系统里展开它们。

### 3.3 Keil 工程（.uvprojx）

没有 CMake 的 Keil 工程，先从 `.uvprojx` 生成编译库：

```cmd
:: 生成 <project>\.cppgraph\compile_commands.json
python -m cppgraph keil --project D:\proj

:: 指定工程文件 / target / 输出位置
python -m cppgraph keil --project D:\proj --uvprojx D:\proj\USER\STemWin.uvprojx ^
  --target "STemWin MCULCD" --out D:\proj\.cppgraph\compile_commands.json

:: 建索引
python -m cppgraph index --project D:\proj ^
  --compile-db D:\proj\.cppgraph\compile_commands.json

:: 或一键（生成编译库 + doctor + 索引 + MCP 自测）
scripts\setup.cmd -Project D:\proj -Keil -Clients print
```

生成器读取第一个**有源文件**的 target（可用 `--target` 指定），提取：

- `IncludePath`（相对 `.uvprojx` 所在目录解析）
- `Define`（逗号分隔）
- `FilePath` 源文件列表（`.c/.cpp/.cc/.cxx`）

并自动处理：

- **保留工程宏**。从 0.2.6 起生成器保留显式定义的 `__CC_ARM`。旧编译库需重新生成才能恢复被过滤的宏。
  对于 Clang 不支持的语法，索引会报告诊断，不替换内建函数或改写汇编。
- **ARM 目标**：加 `--target=arm-none-eabi`、`-mcpu=cortex-m4`、`-mfpu=fpv4-sp-d16`、
  `-mfloat-abi=hard`、`-mthumb`。
- **sysroot 头注入**：自动找 STM32Cube 的 `arm-none-eabi-gcc` / GCC include 目录。
- **include 兜底**：Keil 的 IncludePath 经常漏掉某个源文件组（例如 `keyboard.h`），
  生成器会把项目内所有头文件目录追加到 Keil include 之后（Keil 顺序优先）。
- **UTF-16 源码**：带 BOM 的 UTF-16LE/BE 文件在解析时自动转 UTF-8（行号/路径不变），
  不会误判为密文。

### 3.4 GBK / GB18030 源码

```cmd
:: 初始化时写入配置
cppgraph init --source-encoding gbk --index --jobs 4

:: 已有项目：写入 config 后续沿用
cppgraph index --source-encoding gbk --jobs 4

:: 大工程建议 jobs 2-4，先控制内存；--max-file-mb 默认 2 MB
```

处理策略：

- 先尝试按 UTF-8 解码；**合法 UTF-8 文件不转码**，直接交给 libclang；
- 只有非法 UTF-8 的文件才按 `source_encoding` 解码，再以 UTF-8 通过 `unsaved_files`
  交给 libclang；
- 因此同一工程里 UTF-8 和 GBK 文件可以混用；
- 解码失败只记录该 TU 错误，不中断整个索引；
- 配置改变（例如 default → gbk）会触发一次全量重建；
- 不写明文临时文件，保持 DLP 边界。

> 如果工程里还有 Big5/Shift-JIS 等混合旧编码，目前只支持一个全局旧编码；建议先统一
> 转 UTF-8，或分项目索引。

### 3.5 自动发现（init --auto）

不确定编译库在哪时，让 cppgraph 自己找：

```cmd
cd /d D:\proj
cppgraph init --auto --index
```

扫描规则：

- 递归查找 `compile_commands.json` 和 `*.uvprojx`；
- 跳过隐藏目录、`.cppgraph`、`.git`、`.venv`、`node_modules` 等；
- 只有 1 个候选：直接使用；
- 有多个候选：列出编号，让用户输入 `1..N` 选择（回车默认 1）；
- 非交互环境（管道/CI）遇到多个候选会报错并列出命令，需改用：
  ```cmd
  cppgraph init --compile-db "<path>"
  cppgraph init --keil --uvprojx "<path>"
  ```

常用组合：

```cmd
:: 只找 Keil 工程
cppgraph init --auto --keil --index

:: 指定 Keil target
cppgraph init --auto --keil --target "STM32F407" --index

:: 显式指定 .uvprojx（不使用 auto）
cppgraph init --keil --uvprojx D:\proj\USER\Project.uvprojx --index
```

`--auto` 不能和 `--compile-db` / `--uvprojx` 同时使用；已有配置时默认不重写，换配置加
`--force`。

---

### 3.6 补充源码集（source_sets）

主 `compile_commands.json` 没有覆盖、但需要阅读/查调用链的源码（复制库、外部组件、
生成代码等）用 source set 导入。

```cmd
:: 项目内复制进来的库
cppgraph sources add ^
  --name foo ^
  --source-dir "libs/foo/src" ^
  --include "libs/foo/include" ^
  --define FOO_STATIC

:: 项目外组件（必须显式允许）
cppgraph sources add ^
  --name bar ^
  --source-dir "D:/external/bar/src" ^
  --include "D:/external/bar/include" ^
  --allow-external ^
  --compile-db "D:/external/bar/build/compile_commands.json"

cppgraph sources list
cppgraph sources remove foo
cppgraph index
```

`.cppgraph/config.json` 的高级形式：

```json
{
  "compile_dbs": [
    "build/compile_commands.json",
    "components/foo/build/compile_commands.json"
  ],
  "source_sets": [
    {
      "name": "foo",
      "roots": ["libs/foo/src"],
      "include_dirs": ["libs/foo/include"],
      "defines": ["FOO_STATIC"],
      "define_files": ["libs/foo/config/foo_macros.h"],
      "undefines": ["FOO_DEBUG"],
      "preinclude": ["libs/foo/config/foo_force.h"],
      "excludes": ["libs/foo/tests/**"]
    }
  ]
}
```

解析优先级：

1. 主 `compile_dbs`；
2. source set 的 `compile_db`；
3. source set 的 profile（`compiler/target/std/flags`）；
4. source set 的 `template`；
5. 主工程同语言、最近目录的真实 TU；
6. 都没有则 warning，不索引。

说明：

- 头文件不是独立 TU；`include_dirs` 只提供 `-I`，头文件由源码 include 后解析；
- 项目内常见 `src/` + `include/` 布局会自动推断 include，非标准布局显式写 `--include`；
- 项目外路径必须 `--allow-external`；
- `sources add` 只写配置，不自动索引；
- `status` 显示 `source sets` / `extra TUs`，`files` 标记 `[extra:name]`；
- 精确 compile DB 是外部构建系统生成的真实文件，工具不会仅凭源码推断出精确 DB；
- 复杂宏头/函数式宏用 `preinclude`；简单 `#define`/key=value/JSON 宏文件可直接导入；
- 近似来源会在 `show` 位置后标 `[extra]`。

---

## 4. 第一次索引

### 4.1 先跑 doctor

```cmd
python -m cppgraph doctor --project D:\proj ^
  --sample D:\proj\src\a.cpp ^
  --compile-db D:\proj\build
```

重点看：

```text
libclang load: OK
index dir write: OK (D:\proj\.cppgraph)
sample: ...
  NUL bytes: 0          <-- 非 0 基本就是读到密文/二进制
parse: OK  (xxx function/method decls, xxx call expressions)
  diagnostics (errors): 20
```

- `NUL bytes` 非 0：当前 `python.exe` 没有解密权限，换解释器。
- `index dir write: ERROR`：Python 不能写项目目录，索引放不下；需要 DLP 放行或换路径。
- `diagnostics (errors)` 不为 0：先看是不是 GCC 内建函数/CMSIS 头（`arm_acle.h` 等）。
  ARM GCC 头里有些内建函数 Clang 不识别，属常见情况；`parse: OK` 且 AST 有符号即可用。

### 4.2 建索引

```cmd
python -m cppgraph index --project D:\proj --compile-db D:\proj\build --jobs 4
```

常用参数：

| 参数 | 作用 |
|---|---|
| `--project` | 工程根目录（默认当前目录） |
| `--compile-db` | 目录或 `compile_commands.json` |
| `--db` | 自定义索引路径（默认 `<project>/.cppgraph/graph.db`） |
| `--jobs` | 解析进程数（默认 CPU 数，最多 8） |
| `--mode basic/standard` | 选择分析范围。新 CLI 索引默认 standard，后续沿用已有模式 |
| `--memory-limit 8G` | 解析和写入进程的采样软预算，支持 K、M、G，按 1024 换算 |
| `--timeout 600` | 单个解析任务限时，单位秒，默认 0 表示不限制 |
| `--force` | 忽略缓存与恢复检查点，全量重解析 |
| `--exclude` | 排除文件，可重复指定，覆盖配置中的排除规则 |
| `--max-file-mb` | 单文件大小上限，默认 2 MB |
| `--log [FILE]` | 追加 UTF-8 日志，省略路径时写入项目的 `.cppgraph/index.log` |
| `--quiet` | 只输出一行摘要，仍可同时使用 `--log` |

运行过 `cppgraph init` 时，`index` 会自动读取 `.cppgraph\config.json`（compile DB、DB 路径、
exclude、jobs、max-file-mb、sample）；上面的命令行参数可以省略，显式参数仍然优先。

```cmd
cppgraph index          :: 读配置，增量更新
cppgraph index --force  :: 读配置，全量重建
cppgraph index --log logs/build.log
cppgraph index --quiet --log
cppgraph help index
cppgraph status         :: 读配置，查看状态
```

#### 分析范围与恢复

| 模式 | 适用范围 |
|---|---|
| `basic` | 符号、包含、直接调用、注册、继承、基础未解析记录和诊断 |
| `standard` | 增加未解析调用的证据细节（调用对象类型、参数、重载候选等） |

`init --index`、`index` 和 `watch` 都支持上述模式与预算。`index_project` 省略模式时使用 `standard`，传 `mode=None` 使用已有索引的模式或 CLI 默认规则。
原 `full` 变量数据流模式已移除；旧 full 索引下一次 `cppgraph index` 会按 `standard` 重建。
`status` 显示当前模式。切换模式需要重新解析所有选定的编译单元。
要并存多个分析范围，可通过 `--db` 指定各自的数据库路径。

每个工作进程最多处理一个在途任务。主进程逐个消费压缩结果，每 8 个完整解析的单元提交一次独立检查点。
主图在合并成功后一次提交，更新期间查询仍可读取旧图。
中断后保留数据库旁的 `graph.db.resume`，重新运行相同命令会验证参数、已记录源文件和项目头文件的大小及时间戳。
检查点只复用完整解析的结果。已完成的解析可跳过，主图写入仍需重放。成功发布后清理本次检查点。
检查点含项目符号和源代码片段，按索引相同的访问权限保存。请预留数据库、WAL 和检查点的临时空间。
外部系统头文件或生成文件变化未被记录时，请用 `--force`。

Windows 统计主进程和解析进程的私有提交量，Linux 读取 /proc 的驻留内存，可用内存不足时会减小并发。
该预算依赖系统采样，无法保证原生内存瞬时峰值或 SQLite 临时文件大小。单个任务超时或工作进程异常退出会产生失败记录，
下一次索引会重试。内存不足时可先降低 `--jobs`。

进度写入标准错误流。终端原地刷新，重定向时按行输出。扫描、解析和写库各有独立的进度条。
多进程按实际完成数统计，进度条后的文件名是一个尚未完成的文件。下面是部分输出示例。

```text
cppgraph: 26 translation units, 26 to index, 4 worker(s)
12s Parse [########--------]  50% 13/26 main.cpp
22s | waiting 10s | Parse [########--------]  50% 13/26 main.cpp
```

等待提示表示进度计数没有变化。可在工程根目录的另一个 PowerShell 窗口运行
`Get-Content .cppgraph/index.log -Tail 20 -Wait -Encoding UTF8` 查看最新记录。
自定义日志的相对路径从当前工作目录解析。日志含路径和解析诊断，对外分享前请检查内容。

### 4.3 查看状态

```cmd
python -m cppgraph status --project D:\proj
```

```text
cppgraph index
  db: D:\proj\.cppgraph\graph.db
  project: D:\proj
  indexed at: 2026-11-25 23:47:40
  libclang: libclang 18.1.1
  nodes: 1577
  edges: 897  {'calls': 897}
  files: 62
  unresolved calls: 10
  stale files: 0
```

`stale files > 0` 表示磁盘已变但索引未更新，重新跑 `index` 即可。

### 4.4 增量与自动同步

- 改 `.cpp`：只重解析该 TU。
- 改头文件：重解析所有（递归）包含它的 TU。
- 改编译参数：该 TU 的参数摘要变化，自动重解析。
- 删除文件：对应 TU 的边/节点会清理。

自动轮询同步（适合常驻）：

```cmd
python -m cppgraph watch --project D:\proj --compile-db D:\proj\build --interval 5
```

它每 5 秒跑一次增量索引；`Ctrl+C` 停止。想更实时可以调小 `--interval`，但会更频繁扫文件。

### 4.5 索引放在哪

默认 `D:\proj\.cppgraph\graph.db`，目录内自带 `.gitignore`，不会误提交。
**不要**把索引放到 `%TEMP%` 或非受保护盘——库里会有符号名、签名、路径等元数据，
放在加密区内在静态时同样受 DLP 保护。

### 4.6 排除与规模控制

默认会跳过这些目录：`.git`、`.svn`、`build`、`out`、`third_party`、`3rdparty`、
`external`、`vendor`、`node_modules`、`.venv`、`__pycache__` 等。

额外排除：

```cmd
python -m cppgraph index --project D:\proj --compile-db D:\proj\build ^
  --exclude "Drivers/*" --exclude "*/generated/*"
```

大仓库建议先索引 `src/` + `include/` 对应的子集，确认查询有用后再放开。

### 4.7 全量重建 / 清理

```cmd
python -m cppgraph index --project D:\proj --compile-db D:\proj\build --force
rmdir /s /q D:\proj\.cppgraph
```

`--force` 重建完成后会自动执行 `VACUUM` 压缩索引库。实测 Keil 工程（80 TU）
从 79 MB 降到 11 MB；正常增量索引不会重写整个库。

---

## 5. 查询命令详解

符号写法：`Foo`、`Foo::bar`、`Namespace::Class::method` 都可以；带参数列表
（`Foo::bar(int)`）会被自动去掉参数部分。同名重载会列出多个候选。

**先选对工具：**

| 你想问 | 用哪个 |
|---|---|
| 谁调用了 X | `callers` / `tree --direction callers` |
| X 调用了谁 | `callees` / `tree --direction callees` |
| A 到 B 的完整调用链路 | `path`（必须 from + to） |
| 改 X 会影响谁 | `impact` |
| 了解一个区域 | `context` |
| X 的直接上下文 | `show` / `show --file` |
| 谁派生/实现了 X | `implementations` |
| 改文件影响哪些测试 | `affected` |
| 头文件循环包含 | `cycles` |

### 5.1 `search`：按名字找符号

```cmd
python -m cppgraph search Scope_Init --project D:\proj
python -m cppgraph search "timer" --project D:\proj --limit 30
```

```text
Symbols matching "Scope_Init" (1):
- Scope_Init [function]  Src/scope.cpp:232  Scope_Init()
```

> `search` 只搜**符号名**，不搜文件名。`rs422` 搜不到 `rs422.c`；按文件名查请用
> `show --file HARDWARE/RS422/rs422.c`，或先搜该文件里的函数名（如 `uart1_init`）。

### 5.2 `show`：看一个符号的直接上下文

```cmd
python -m cppgraph show Scope_Init --project D:\proj

:: 也可以按文件读：行号 + includers + TU
python -m cppgraph show --file Src/scope.h --start 1 --end 120 --project D:\proj
```

符号模式输出定义位置、签名、直接 callers/callees 数量与前几条；`--file` 模式输出
带行号的源码、直接 includers 和索引到它的 TU。

如果符号只解析到**声明**（例如 `uart_init` 在 `usart.h`，而 `usart.c` 不在 Keil 工程），
输出会明确标：

```text
[declaration only] no definition in the indexed compile units
note: only a declaration was indexed; no definition belongs to this compile DB.
```

这不是漏边，而是该 `.c` 不在 `compile_commands.json` 里（或被 exclude）。

`--start/--end` 超过文件末尾时不会抛异常：
- start 超过 EOF：返回 `requested start 500 is past EOF`；
- end 超过 EOF：自动钳制到末行，并提示 `requested end ... clamped to ...`。

### 5.3 `callers`：谁调用了它（上游）

```cmd
python -m cppgraph callers Scope_Init --project D:\proj
python -m cppgraph callers Scope_Init --project D:\proj --depth 3 --limit 50
python -m cppgraph callers Scope_Init --project D:\proj --caller "main" --site-limit 0
```

```text
Callers of Scope_Init [function] (depth 1):
  [depth 1] 1 symbol(s), 4 call site(s)
  - main [function]  Src/main.cpp:25  — 4 call site(s)
      via call at Src/main.cpp:40:5 [direct]
      via call at Src/main.cpp:71:3 [direct]
      via call at Src/main.cpp:96:9 [direct]
      ... 1 more call site(s) not shown; use cppgraph_callers "Scope_Init" --caller id:... --site-limit 0 to see all.
```

计数分两类：`symbol(s)` 是不同 caller 函数的数量，`call site(s)` 是源码调用位置的数量。
同一个 caller 调用多次仍计为 1 个 caller，但每次调用各算一个 call site。
每个 caller 默认预览前 3 个调用点（`--site-limit 3`），`--site-limit 0` 显示全部；
超过 `--limit` 的 caller 和超过 `--site-limit` 的调用点都会明确提示剩余数量及继续查询的方法。
`--caller <限定名或 id:<USR>>` 只查看一个 caller 并拿全它的调用点。

- 会展开**虚函数族**：基类虚函数的调用者、各派生类 override 的调用者合并展示。
- `depth` 是层数，`limit` 是每层最多显示多少个 caller 符号。
- 输出里的 `via call at` 是**调用点**，不是定义点；`via registration at` 是注册点。

### 5.4 `callees`：它调用了谁（下游）

```cmd
python -m cppgraph callees Scope_Init --project D:\proj
python -m cppgraph callees Derived::f --project D:\proj --depth 2
python -m cppgraph callees Scope_Init --project D:\proj --callee "ComputePhaseInc" --site-limit 0
```

```text
Callees of Scope_Init [function] (depth 1):
  [depth 1] 3 symbol(s), 3 call site(s)
  - ComputePhaseInc [function]  Src/scope.cpp:68  — 1 call site(s)
      via call at Src/scope.cpp:252:5 [direct]
  - BuildSineLut [function]  Src/scope.cpp:59  — 1 call site(s)
      via call at Src/scope.cpp:201:9 [direct]
  - TimerInit [function]  Src/scope.cpp:212  — 1 call site(s)
      via call at Src/scope.cpp:260:5 [direct]
```

`callees` 只报**指定符号自身**的调用（不把虚函数族混进起点，否则直接调用会被当成
“已访问”而漏掉）。想看虚函数改写者各自调了什么，分别查它们。

`callees` 与 `callers` 一样：每个 callee 默认预览前 3 个调用点，`--site-limit 0` 显示全部，
`--callee` 下钻到单个 callee。`call_tree` 是展示树，会受 `--max-nodes` / `--max-children` 截断
（截断时会明确提示）。

### 5.5 `tree`：调用树

```cmd
python -m cppgraph tree Scope_Init --project D:\proj --depth 3
python -m cppgraph tree TIM2_IRQHandler --project D:\proj --direction callers --depth 3
```

```text
Scope_Init [function]  Src/scope.cpp:232  Scope_Init()
├─ ComputePhaseInc [function]  Src/scope.cpp:68
├─ BuildSineLut [function]  Src/scope.cpp:59
└─ TimerInit [function]  Src/scope.cpp:212
   ├─ HAL_NVIC_SetPriority [function]  Drivers/.../stm32f4xx_hal_cortex.c:163
   └─ HAL_NVIC_EnableIRQ [function]  Drivers/.../stm32f4xx_hal_cortex.c:185
```

`--direction callers` 反过来向上展开。`--max-nodes` 控制总节点预算，防止大图刷屏；
`--max-children` 控制每个节点最多展开多少个子调用（默认 25）。

child 超限 / 节点预算耗尽时输出会明确写：

```text
... 18 more (child limit 5; increase --max-children or use callees --depth N)
note: 18 child call(s) omitted by the per-node limit 5; the tree is not exhaustive.
```

因此 tree 不会被误读成“完整调用列表”；完整列表用 `callees --depth N`。

### 5.6 `path`：两点之间的完整调用路径（最核心）

```cmd
python -m cppgraph path main HAL_NVIC_EnableIRQ --project D:\proj
python -m cppgraph path Scope_Init Scope_TimerTick --project D:\proj --max-depth 12 --max-paths 5
```

```text
Call paths from 'main' to 'HAL_NVIC_EnableIRQ' (1):
Path 1 (3 hop(s)):
  main [function]  Src/main.cpp:25
    -> Scope_Init [function]  Src/scope.cpp:232   [call at Src/main.cpp:40]
    -> TimerInit [function]  Src/scope.cpp:212   [call at Src/scope.cpp:268]
    -> HAL_NVIC_EnableIRQ [function]  Drivers/.../stm32f4xx_hal_cortex.c:185   [call at Src/scope.cpp:226]
```

- 方向是**从调用者到被调用者**。查不到时先确认方向，或加大 `--max-depth`。
- `path` 也会遍历 `[registered]` 边（RTOS 任务入口、回调注册），与 `callers` /
  `call_tree` / `impact` 保持一致；路径中的注册关系标 `[registered]`。
- `--max-paths` 会给出多条最短路径（前 3 条默认）。
- 两个符号解析到同一个节点时直接提示。
- **必须同时给 FROM 和 TO**。只问“某个函数调用了谁”请用 `callees` 或
  `call_tree --direction callees`；只问“谁调用了它”用 `callers`。只给一端时
  MCP 会返回明确提示，而不是误报“没有调用”。

### 5.7 `impact`：改这个符号会影响谁

```cmd
python -m cppgraph impact Scope_TimerTick --project D:\proj --depth 2
```

输出包括：

1. 反向调用者（逐层）
2. 虚函数改写者
3. **头文件编译影响面**：如果符号定义在头文件里，列出所有（递归）包含该头的 TU

```text
Impact of Scope_TimerTick [function] (what can break, depth 2):
  [depth 1] 1 symbol(s)
  - TIM2_IRQHandler [function]  Src/stm32f4xx_it.cpp:46  (via Src/stm32f4xx_it.cpp:51)
```

改动代码前的推荐动作：`impact` → `callers` → `context`。

> 头文件编译影响面目前只在**符号定义本身位于头文件**时自动列出。若符号声明在
> `rs422.h`、定义在 `keyboard.c`（如 `KeyScan_3X7`），声明头没有作为独立节点保存，
> 需把 `rs422.h` 传给 `affected` 来获取重编译 TU。这是当前设计边界。

### 5.8 `context`：给 AI 的上下文包

```cmd
python -m cppgraph context "scope initialization and timer" --project D:\proj ^
  --max-files 6 --max-tokens 12000
```

输出 Markdown：

- 匹配到的符号 + 定义附近的源码（带行号）
- 每个符号的 `Called by` / `Calls`
- 种子符号之间的短调用路径
- 有字符预算，超了会截断并提示

这是“让 AI 一次拿到一个模块的关键上下文”的入口；比逐个文件读省 token。

> 预算是**软约束**：`max_tokens` 按代码块字符近似计算，`max_files` 只限制渲染的文件数；
> 头部统计仍是全部匹配文件。需要更小的包时，减小 `--max-files` / `--max-tokens`。

### 5.9 `status`

```cmd
python -m cppgraph status --project D:\proj
```

看索引时间、节点/边数、`unresolved calls`、`stale files`。有 unresolved 时行尾会提示
`(run cppgraph unresolved)`。

### 5.10 `implementations`：派生/实现/改写

```cmd
python -m cppgraph implementations Base --project D:\proj
python -m cppgraph implementations Base::f --project D:\proj
```

- 类/结构体：沿 `inherits` 边反查所有派生类型（可多层）；
- 方法：列出虚函数族里的基类和派生改写者，带 `[virtual]` 标记。

### 5.11 `affected`：改文件影响哪些测试/依赖

```cmd
python -m cppgraph affected Src/foo.h --project D:\proj
python -m cppgraph affected Src/foo.h --tests-only --project D:\proj
```

- 不给文件时，用索引里 mtime/size 变化的文件；
- 基于 `includes` 图做反向依赖；
- 测试文件识别是启发式（`tests/`、`test_*`、`*_test`、`*.test.*` 等），
  输出会同时给 dependents 和受影响的 TU（编译面）。

#### `change-impact`：从 CodeDiff JSON 做结构化影响分析

```cmd
codediff compare ..\old ..\new --format json --output change.json
python -m cppgraph change-impact --diff change.json --format json --output impact.json
```

`change-impact` 读取 CodeDiff 的 `schema_version: 1` JSON 报告，把新侧变更行映射到 cppgraph 中的函数/方法/类型等符号，再输出结构化影响候选：

- direct 符号：与 `changed_ranges.new` 重叠的最内层定义/声明（`changed_lines` 为 1-based 新文件行号）；
- enclosing 符号：包含变更行的外层类型，仅作上下文；
- 对 direct 符号做反向 `calls` / `registers` / `overrides` 查询，每项带 `via`、`edge_kind`、`site`、`confidence`、`virtual` 证据；
- include 层面的 dependents、tests、TUs 和 include 路径；
- 未索引文件、删除的文件、没有符号覆盖的变更行以 warning 返回（第一版不用旧版本索引解析删除项）。

常用参数：`--diff FILE`（必填，`-` 读 stdin）、`--project DIR`（默认 report 的 `root_new`）、`--db DB`、`--depth N`、`--limit N`、`--max-symbols N`、`--format text|json`、`--output FILE`。它只给静态证据，不判断业务风险；`coverage_note` 和 warnings 应交给 Agent 一并考虑。

MCP 中提供同名工具 `cppgraph_change_impact`：必填 `diff`（CodeDiff JSON 路径，绝对或相对 `projectPath`），可选 `projectPath`、`depth`、`limit`、`max_symbols`、`max_chars`。默认 `max_chars=12000`；超出预算时返回仍是合法 JSON 的精简结果（带 `truncated: true`），不会从中间截断。工具声明 `outputSchema`，结果同时返回 `structuredContent` 对象和等值的 `content[].text` JSON（兼容只读 text 的客户端）。CLI 仍可用于完整落盘报告。

### 5.12 `cycles`：循环 include

```cmd
python -m cppgraph cycles --project D:\proj
python -m cppgraph cycles --limit 20 --project D:\proj
```

输出 `a.h -> b.h -> a.h` 形式的环；**有环时退出码为 1**（同 CodeGraph），方便 CI 使用。

### 5.13 `unresolved`：审计无法解析的调用

```cmd
python -m cppgraph unresolved --project D:\proj
python -m cppgraph unresolved --limit 50 --project D:\proj
python -m cppgraph unresolved --file USER/main.c --project D:\proj
python -m cppgraph unresolved --tu Src/main.cpp --project D:\proj
python -m cppgraph unresolved --category indirect --project D:\proj
```

默认按完整证据合并跨 TU 重复项。标题中的 matching 和 in index 都按原始记录计数。
同一行列可以有不同调用者、类别或候选，合并时保留这些差异。完整输出标出示例 TU。
需要逐条核查时使用 `--group-by none --detail full`，按位置统计使用 `--group-by location`。
MCP 对应的选项为 `group_by` 和 `detail`。更改筛选、分组或索引后从 cursor 0 重新开始。

可用 `cppgraph diagnostics --group-by cause` 初步分类编译诊断，再用 `--group-by none`
核对原始消息。用 `cppgraph show "ns::run(int)"` 或候选项中的完整 `"id:…"` 选择重载。
更多迁移说明和实测见 [查询可靠性验证](QUERY-RELIABILITY.md)。

```text
Unresolved calls (1 matching, 1 in index):
  external=1
- [external] Round1 -> cos at src/math.c:366  [TU src/math.c]
...
```

用 `--category` 区分索引范围外声明（external）、编译器内建函数（builtin）、
间接调用（indirect）、有歧义的引用（ambiguous）和证据不足的调用（unknown）。
`status` 汇总这些调用点，合计数包含外部库调用。间接调用会保留调用点、
`reason`、调用对象类型和参数等 AST 证据，但不再推断具体候选目标，
也不会生成直接调用边。

`--file` / `--tu` 支持三种写法，不必是绝对路径：

```cmd
cppgraph unresolved --file HARDWARE/RS422/rs422.c   :: 项目相对路径
cppgraph unresolved --file rs422.c                  :: 文件名
cppgraph unresolved --tu HARDWARE/RS422/rs422.c     :: 相对 TU
```

### 语义边界

- 回调/RTOS 任务入口：函数作为参数传入（如 `OSTaskCreate(task_entry, ...)`）会生成
  `[registered]` 边；`callers task_entry` 会显示注册它的调用者。它是**引用关系**，不是
  语法调用；更复杂的函数指针链仍需人工确认。
- 宏展开产生的调用按 AST 引用和声明位置分类。
- `implementations` 在纯 C 工程里通常没有意义（没有继承/虚函数）。
- `affected` 无参模式用的是索引里 mtime/size 变化的文件，**不读取 git 状态**；做增量评审
  请显式传入 `git diff --name-only` 的结果。
- 只声明无定义：先确认定义文件是否真的参与构建，再把它的 `.c/.cpp` 加进
  `compile_commands.json`（或调整 exclude）。

---

### 5.14 `references`：查找符号被引用的位置

```cmd
cppgraph references A::member
cppgraph references local --limit 20
cppgraph references Holder::ptr --detail full
```

类似 IDE 的 Find All References。索引时会记录 AST 中的语义引用位置，按符号返回：

- 相对路径、行号、列号与所在行源码（`--detail summary` 关闭片段）；
- 符号定义位置（索引中有定义时）；
- 函数、方法、类型、字段、全局变量和局部变量均可查。

`--limit N` 控制每页条数，`--cursor` 翻页。局部变量同名时用限定名（例如 `attach::local`）或 id 精确选择。
结果只包含已索引的项目文件中的引用；它不是数据流分析，不表示值从哪里来、到哪里去。
原 `--mode full` 与 `cppgraph dataflow` 变量数据流功能已移除；间接调用候选分析（callable_flow）也已移除。`unresolved --category indirect` 仍列出间接调用点及 AST 证据，但不会给出候选目标。

### 5.15 `ast`：按需查询 Clang AST

```cmd
cppgraph ast bump
cppgraph ast Payload::value --depth 3
cppgraph ast --file src/main.cpp
cppgraph ast --file src/main.cpp --line 42 --column 9
```

- 按索引符号找到所在文件和位置，用该 TU 的编译参数经 libclang 按需重新解析；
- `--file` 可以给翻译单元，也可以给已索引的头文件（用包含它的 TU 解析）；
- `--line`（可选 `--column`）返回该位置对应的 AST 节点，再展开它的子树；
- `--depth` 默认 2，`--limit` 默认 80，`--max-chars` 控制输出预算；
- 输出为缩进树：Clang cursor 的 kind、spelling/type 及 file:line:column；达到深度/节点上限会明确提示；
- 只读，不写索引。每次调用重新解析一个 TU，可能比普通 SQLite 查询慢。

### 5.16 `declarations`、`type-definition`、`type-hierarchy`

对应 IDE 的 Go to Declaration / Prototype、Go to Type Definition 和类型层次。

```cmd
cppgraph declarations compute
cppgraph type-definition Holder::ptr
cppgraph type-hierarchy Leaf --depth 4
```

- `declarations SYMBOL`：列出声明/原型和定义位置，包括头文件中的声明；同一 TU 内也分别保留声明与定义记录；局部变量会通过已索引引用位置回查声明；
- `type-definition SYMBOL`：用 libclang 解析声明的类型，指针/引用/数组取元素类型，再返回类型定义位置；也支持局部变量，内建类型会说明无可查类型定义；
- `type-hierarchy CLASS [--depth N] [--limit N]`：沿 `inherits` 边向上列基类、向下列派生类型（默认 depth 4、limit 100）；方法重写用 `implementations`；
- MCP 工具：`cppgraph_declarations`、`cppgraph_type_definition`、`cppgraph_type_hierarchy`；均支持 `max_chars`。

---



## 6. 典型工作流

### 6.1 做一次代码评审（读改动 + 看链路）

```cmd
python -m cppgraph impact ChangedFunction --project D:\proj --depth 2
python -m cppgraph callers ChangedFunction --project D:\proj --depth 2
python -m cppgraph context "ChangedFunction and its callers" --project D:\proj
```

在 Claude/Codex 里可以直接说：

> 先用 cppgraph_impact 看 `ChangedFunction` 的影响面，再用 cppgraph_callers 确认调用点，
> 最后用 cppgraph_context 拉取相关源码，再开始评审。

### 6.2 追一条跨模块链路

```cmd
python -m cppgraph path InterruptHandler ParserRun --project D:\proj --max-depth 12
```

### 6.3 理解一个模块

```cmd
python -m cppgraph tree Module_Init --project D:\proj --depth 3
python -m cppgraph context "Module_Init" --project D:\proj --max-files 8
```

### 6.4 改头文件前评估重编范围

```cmd
python -m cppgraph impact SomeHeaderFunction --project D:\proj
```

即使函数没有调用者，`header compile impact` 也会列出包含该头的 TU。

---

## 7. 接入 AI 客户端

### 7.1 管理 MCP：cppgraph mcp reload / uninstall

```cmd
cppgraph mcp reload --print                 :: 预览要写入的配置
cppgraph mcp reload                         :: 交互选择客户端并重新注册
cppgraph mcp reload --client all            :: 非交互：重新注册三个客户端
cppgraph mcp reload --client claude --print
cppgraph mcp uninstall                      :: 交互选择要卸载的客户端
cppgraph mcp uninstall --client all --yes   :: 非交互：直接删除
```

- 两个子命令只操作**用户级 MCP 配置**，不再区分 local/global；
- 旧的 `agent`、`install`、`uninstall` 命令已移除；
- `--client claude|codex|dsh|all`：省略时在终端显示交互菜单，非交互环境必须显式传；
- `--python PY`：写入配置的 Python 可执行文件（`reload`）；
- `--db DB`：可选，只有显式传入时才固定数据库路径；正常使用不要传；
- `--print`：只打印配置，不写文件（`reload`）；
- `--yes`：跳过卸载确认（`uninstall`）；
- `mcp uninstall` 还会尽力清理当前项目里旧版本留下的 `.mcp.json`、`.codex/config.toml` 注册。

### 7.2 cppgraph init 的交互注册

`cppgraph init` 成功后会检测 stdin：

- 如果 stdin 是交互终端，弹出客户端菜单（Claude Code / Codex / DeepSeek Harness / 全部 / 跳过）；
- 可输入多选编号（如 `1,3`）；输入 `0` 或直接回车跳过；
- 非交互环境（管道、CI、Agent 后台调用）自动跳过，不会阻塞或报错；
- 加 `--no-mcp` 可在交互终端里也跳过这次询问。

交互选择后等价于执行一次 `cppgraph mcp reload --client ...`。如果需要在脚本里非交互注册，请在初始化后单独运行 `cppgraph mcp reload --client ...`。

### 7.3 项目无关的 MCP 配置

默认写入的启动参数只是：

```text
-m cppgraph.mcp_server
```

MCP 服务启动后按以下优先级确定当前项目：

1. 客户端 `initialize` 的 `rootUri` / `workspaceFolders`；
2. 客户端支持 MCP roots 时发送的 `roots/list`；
3. 回退到进程当前目录向上找 `.cppgraph/`。

所有项目查询工具（`cppgraph_search`、`cppgraph_callers`、`cppgraph_status` 等）都接受可选的 `projectPath`（项目根目录或文件路径），可让同一个 server 查询其他项目。没有默认项目时，工具会返回“请传 projectPath”的提示，不会误连别的项目。

各客户端默认写用户级配置：

- Claude Code：`claude mcp add --scope user ...`（可通过 `claude mcp list` 查看）；
- Codex：通过 `codex mcp add cppgraph -- ...` 写 `/.codex/config.toml`；
- DeepSeek Harness：写 `%USERPROFILE%\.dsh\cordis.patch.yml` 或 `$DSH_HOME`；该 profile 需要先安装 `@deepseek-ai/dsh-mcp-client` 插件。

### 7.4 启动 MCP stdio server

不需要启动客户端也能自测，直接运行模块：

```cmd
python -m cppgraph.mcp_server
```

旧的 `cppgraph mcp`（直接启动 stdio server）已改为管理子命令；继续使用 `python -m cppgraph.mcp_server` 或安装后的等价入口。调试时也可以显式固定一个 DB：

```cmd
python -m cppgraph.mcp_server --db D:\proj\.cppgraph\graph.db
```

### 7.6 MCP 服务自测

不启动客户端也能测协议：

```cmd
python -m cppgraph.mcp_server --db D:\proj\.cppgraph\graph.db
```

然后从 stdin 输入一行 JSON（示例）：

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{}}}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"cppgraph_path","arguments":{"from":"main","to":"SomeFunction"}}}
```

应分别看到 initialize 结果、16 个工具、路径文本。

#### 双语帮助

```powershell
cppgraph help --cn
cppgraph help index --cn
cppgraph help --cn sources add
cppgraph help modes --cn
cppgraph help performance --cn
cppgraph help recovery --cn
cppgraph help troubleshooting --cn
```

省略 `--cn` 使用英文。MCP 工具 `cppgraph_help` 只读取帮助，不会执行命令或修改索引。
`topic` 使用 CLI 命令名，例如 `show` 对应 `cppgraph_node`，`tree` 对应 `cppgraph_call_tree`。
也可使用以上专题名。省略 `language` 默认英文，设为 `cn` 返回中文。

```json
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"cppgraph_help","arguments":{"topic":"sources add","language":"cn"}}}
```

### 7.7 MCP 工具速查

| 工具 | 参数 |
|---|---|
| `cppgraph_search` | `query`, `limit` |
| `cppgraph_node` | `symbol`，或 `file` + `start` / `end` |
| `cppgraph_callers` | `symbol`, `depth`, `limit`, `relation`, `site_limit`, `caller` |
| `cppgraph_callees` | `symbol`, `depth`, `limit`, `relation`, `site_limit`, `callee` |
| `cppgraph_call_tree` | `symbol`, `direction`(`callees`/`callers`), `depth`, `max_nodes`, `max_children` |
| `cppgraph_path` | `from`, `to`, `max_paths`, `max_depth` |
| `cppgraph_impact` | `symbol`, `depth`, `limit` |
| `cppgraph_context` | `query`, `max_files`, `max_tokens` |
| `cppgraph_implementations` | `symbol` |
| `cppgraph_affected` | `files`（可选数组）, `tests_only` |
| `cppgraph_change_impact` | `diff`（CodeDiff JSON 路径，相对项目根或绝对）, `depth`, `limit`, `max_symbols`, `max_chars` |
| `cppgraph_cycles` | `limit` |
| `cppgraph_unresolved` | `limit`, `tu`, `file`, `category`, `reason`, `function`, `group_by`, `cursor` |
| `cppgraph_references` | `symbol`, `limit`, `cursor`, `detail`, `max_chars` |
| `cppgraph_ast` | `symbol` 或 `file`+`line`/`column`, `depth`, `limit`, `max_chars` |
| `cppgraph_declarations` | `symbol`, `max_chars` |
| `cppgraph_type_definition` | `symbol`, `max_chars` |
| `cppgraph_type_hierarchy` | `symbol`, `depth`, `limit`, `max_chars` |
| `cppgraph_help` | `topic`（默认 overview）、`language`（en 或 cn）、`max_chars` |
| `cppgraph_status` | `detail`, `max_chars` |
| `cppgraph_diagnostics` | `file`, `tu`, `function`, `severity`, `message`, `origin`, `group_by`, `limit`, `cursor` |

除 `cppgraph_help` 外，所有查询工具都额外接受可选的 `projectPath`（项目根目录或文件路径）。不传时使用 MCP root / `roots/list` 解析的默认项目；传了则本次调用访问该项目的索引。`cppgraph_status` 的 MCP 调用默认 `detail=summary`，不含数据库路径和编译输入；要看路径或完整编译输入时显式传 `detail=normal` 或 `detail=full`。

### 7.8 分页、诊断与查询范围

同名类型可在 CLI 和 MCP 的符号参数中加类型前缀，例如 `cppgraph show "struct Item"` 和
`cppgraph show "typedef Item"`。同样支持 `enum`、`union` 和 `class`。反向调用树会展开相关虚方法，
`impact` 单独列出推断的重写关系和基类方法。路径数量按不同的符号序列统计，同一对函数的多处调用只计一次。

升级后执行一次 `cppgraph index`，让旧索引补齐诊断和变量短名。索引覆盖率的分母是本次配置选中的去重翻译单元数，分子包括成功和部分解析的单元。无错误解析率只计成功单元。两项指标都不衡量测试执行覆盖率。

```powershell
cppgraph status --detail summary
cppgraph diagnostics --function main --severity error
cppgraph diagnostics --file common.h --group-by none --limit 10
cppgraph diagnostics --origin toolchain --limit 10
cppgraph diagnostics --origin all --group-by origin
cppgraph unresolved --category external --group-by function
cppgraph unresolved --group-by reason
cppgraph unresolved --category unknown --group-by location
cppgraph unresolved --reason dependent_member --detail full
cppgraph unresolved --reason overloaded_reference --detail full
cppgraph unresolved --reason callable_parameter
cppgraph unresolved --category indirect --detail full --max-chars 4000
cppgraph callees main --relation all
cppgraph references A::member
cppgraph references Holder::ptr --limit 20
```

- `diagnostics` 默认合并位置、级别和消息相同的记录，显示受影响的翻译单元数。`--function` 选取索引中包含该函数的翻译单元，诊断也可能来自头文件或同一单元内的其他函数。支持关联诊断的查询可加 `--no-include-diagnostics` 关闭提示，MCP 中传 `include_diagnostics=false`。
- 诊断的 `--group-by none --detail full` 额外显示 libclang 的 category、option、ranges、notes 和 fix-its；这些修复建议不会自动应用。默认分组输出保持原样。
 - 诊断按来源分为 `project` 和 `toolchain`。来自系统头或因 GCC/MSVC 等目标工具链与 libclang 内建不兼容产生的诊断归为 `toolchain`；它们只作警告，不计入项目错误数，也不会让只有该告警的 TU 变成 partial。`diagnostics` 默认只看 `project`，并在有隐藏项时显示数量和 `--origin toolchain` 提示；`--origin all` 显示全部，`--group-by origin` 汇总。`status` 会显示 `Toolchain diagnostics: N in M TU(s)`。libclang 解析使用 `-ferror-limit=0`，工具链诊断再多也不会提前停止。
- `diagnostics`、`unresolved` 支持分页；`references` 使用 `--limit` / `--cursor` 翻页。看到 `Next cursor: 20` 时，在相同查询上加 `--cursor 20`。游标表示记录偏移量，重建索引或变更过滤条件后从第一页重新查询。预算容不下单条记录时提高 `--max-chars`，最低 256。普通树和追踪输出按行截断，需调整预算或深度。
- 所有 MCP 工具的 `max_chars` 默认值为 12000 字符，显式设置可提高预算。`context` 还受 `max_tokens` 限制。支持 `detail` 的工具可选 `summary`、`normal` 或 `full`。未解析调用在 `detail=normal/full` 下显示调用对象、参数和可见重载等 AST 证据；不再进行候选目标遍历。
- `--group-by location` 按文件、行、列合并不同翻译单元中的记录，显示原始记录数和翻译单元数。同一位置可能有多个宏展开或嵌套表达式。取消分组可查看每条记录。
- `--group-by reason` 按调用分类和 AST 证据汇总。`dependent_member` 给出能提取的成员名称、接收对象和类型。`overloaded_reference` 显示可见声明数量，最多保存 32 条签名及位置。即使只看到一个声明，模板实例化时的最终选择仍可能变化。零候选的引用仍保留在 `unknown`。
- 间接调用可按 `lambda`、`functor`、`callable_parameter`、`dependent_callable` 和 `function_pointer` 筛选。它们仍记录调用点及 AST 证据，但不再保存候选目标。`unclassified` 表示没有更细的原因标记，可配合 `--category unknown` 查看。
- `relation` 可选 `direct`、`virtual`、`registered`、`indirect` 和 `all`。`virtual` 筛选声明为虚方法的调用，无法证明运行期发生了动态派发。`indirect` 仅作为 callees 方向列出根符号发出的未解析间接调用点；callable_flow 候选关系已移除，不能按目标反向归因。
- `references` 返回符号的语义引用位置（字段读写、取地址、传参、类型使用等），带文件和行列；同名局部变量可用限定名或 id 选择。它不是完整数据流，也不追踪指针的指向对象。

给 AI 的提示词示例：

> 需要理解调用链时，优先用 `cppgraph_path`；查上下游用 `cppgraph_callers` /
> `cppgraph_callees`；需要源码上下文用 `cppgraph_context`，不要先 grep 整个仓库。

---

## 8. 加密机部署清单

- [ ] 找到被 DLP 放行的 `python.exe`（最好就是运行 graphify 的那个）
- [ ] 复制 `CodeReview` 目录 + 离线 `wheels`（如不能联网）
- [ ] `python -m pip install libclang`（或离线安装）
- [ ] `python -m cppgraph doctor --project <repo> --sample <real.cpp> --compile-db <build>`
  - [ ] `NUL bytes: 0`
  - [ ] `libclang load: OK`
  - [ ] `index dir write: OK`
  - [ ] `parse: OK`
- [ ] 先索引一个子目录（`--exclude` 掉大部分）验证查询
- [ ] 全量索引，记录耗时
- [ ] `install --client all` 或分别安装
- [ ] 重启客户端，确认工具出现
- [ ] 让 AI 实际回答一条链路，和源码人工核对
- [ ] 确认 `.cppgraph` 在受保护目录内，且不在 Git/网盘同步范围

---

## 9. 常见问题

### 9.1 `libclang` 找不到 / 加载失败

```cmd
python -m pip install libclang
python -m cppgraph doctor --project D:\proj
```

仍失败时设置 `LIBCLANG_PATH` 指向 `libclang.dll`，或安装 LLVM 后指向
`C:\Program Files\LLVM\bin\libclang.dll`。

### 9.2 `TranslationUnitLoadError`

常见原因：

1. 编译参数里还带着源文件/输出文件（本项目已自动剔除 `-c <file>` 和 `-o <file>`）。
2. 交叉编译缺 sysroot 头目录（已自动注入 GCC 的 `arm-none-eabi/include` 等）。
3. 编译参数本身无效。检查未知选项和 `@file` 读取警告。响应文件相对于编译工作目录展开，支持 UTF-8 和带 BOM 的 UTF-16，嵌套上限 12 层，每条命令累计 8 MiB。
4. 文件被 DLP 加密——先看 `doctor` 的 `NUL bytes`。
5. 源码是 UTF-16：本项目已自动识别 BOM 并转 UTF-8；如果 `doctor` 显示 `NUL bytes: (UTF-16 source; ...)` 属正常。
   若没有 BOM 的 UTF-16 文件仍报 NUL，请先转成 UTF-8 或补 BOM。

排查：先用 `doctor --sample <file> --compile-db <build>` 看最小可复现；再把参数逐段删减。

### 9.3 大量 `arm_acle.h` / `__builtin_arm_*` 诊断

ARM GCC 的 CMSIS 头使用 GCC 内建函数，Clang 不一定认识。只要 `parse: OK` 且
AST 里有符号，通常不影响调用图；这些诊断会出现在 `doctor` 和 `status` 的错误摘要里。

### 9.4 索引为空 / 符号很少

- 检查 `--project` 是否是源码根目录（不是 `build`）。
- 检查 `compile_commands.json` 里的文件是否都在 `--project` 下。
- 检查默认排除：`build`、`third_party`、`external`、`vendor` 被跳过；确实需要就
  把它们放到项目内非排除路径，或用 `--exclude` 放宽（默认排除项不能用 `--exclude` 取消，
  需要修改 `config.DEFAULT_EXCLUDE_DIRS`）。
- 检查 `--max-file-mb`：大文件会被跳过；`status`/日志会有提示。

### 9.5 调用链断了

- 间接调用请用 `unresolved --category indirect` 检查调用点、原因和 AST 证据；不提供候选目标。
- **叶子函数没有下游是正常的**：`callees` 为空 / `call_tree` 只有根节点，不代表漏边。
  `unresolved_calls` 记录的是“有调用但解析不到目标”，和“根本没有调用”是两回事。
- 模板实例：USR 去重可能让个别实例合并。
- 虚函数：本项目用“显式继承 + 同名虚函数”推断，输出带 `[virtual]`；跨库/运行时多态
  可能不完整。
- 头文件改动后未重解析：跑 `index` 或看 `status` 的 `stale files`。
- UCOS/FreeRTOS 的 `OSTaskCreate`/`xTaskCreate` 用函数指针传任务入口，静态图不会把
  `main` 连到任务函数；从任务函数本身开始查（例如 `path MainTask GUI_Init`）。

### 9.6 客户端看不到 `cppgraph_*` 工具

- 确认 MCP 配置里的 `command` 是**完整 python.exe 路径**。
- 默认配置不写 `--db`。确认客户端提供的 workspace root / `roots/list` 能解析到有索引的项目，或给工具调用传 `projectPath`。也可在项目目录手动跑一次：
  ```cmd
  "<python>" -m cppgraph.mcp_server
  ```
  然后发一行 `initialize`，看是否有响应。
- Claude：`claude mcp list`；Codex：`codex mcp list`；DSH：`dsh --dump-config`。
- 改完配置要重启客户端。

### 9.7 Codex 的 `mcp add` 没生效

```cmd
codex mcp get cppgraph
codex mcp remove cppgraph
codex mcp add cppgraph -- "<python>" -m cppgraph.mcp_server
```

### 9.8 DSH 找不到工具

确认 `@deepseek-ai/dsh-mcp-client` 插件已装，`cordis.patch.yml` 是 block-style 列表
（不是 `[...]` 或 `{...}`），命令里的 python 路径正确；重启 dsh。

### 9.9 Windows 下 pytest 临时目录拒绝访问

开发机上 `%TEMP%\pytest-of-<user>` 可能被 ACL/DLP 限制，用项目内目录：

```cmd
python -m pytest -q --basetemp .pytest-tmp
```

### 9.10 升级后仍看到旧行为（旧 MCP 进程 / 旧索引）

这是最常见的“明明修了但 AI 没变化”的原因：

1. **已启动的 MCP 服务进程不会加载新代码**。升级 wheel/源码后，必须重启 Claude Code、
   Codex、dsh，或结束旧的 `cppgraph.mcp_server` 进程。
2. **旧索引没有新的 `registers` 边**。`cppgraph status` 的 `edges` 里没有 `registers`，
   说明索引还是旧的；运行 `cppgraph index`（0.6.0 会检测 extraction 版本变化，如 24→25，并自动全量重建）
   或 `cppgraph index --force`。
3. 确认实际使用的是哪个包：

```cmd
python -c "import cppgraph; print(cppgraph.__version__, cppgraph.__file__)"
cppgraph status
```

核对导入路径和 `cppgraph: 0.6.0`。边类型取决于项目，未发现注册关系时可能没有 registers。

查找旧 MCP 进程（Windows）：

```powershell
Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -like '*cppgraph.mcp_server*' } |
  Select-Object ProcessId, CommandLine
```

结束对应 PID 后重启客户端；不要只刷新页面/重问一次。

### 9.11 索引库被锁 / 读旧数据

- 索引器与 MCP 服务可以同时存在（SQLite WAL）。
- 如果 `status` 显示 `stale files`，重新 `index`。
- 极端情况下停掉客户端，删除 `.cppgraph` 后全量重建。

### 9.11 需要 `mcp` 包吗？

不需要。MCP 服务是内置的 newline-delimited JSON-RPC stdio 实现。
`pip install mcp` 可以卸掉。

---

## 10. 性能与规模

- 本机实测：STM32F407_LED（CMake + ARM GCC），26 个 TU，1577 节点 / 897 边，**2.8 秒**（4 worker）。
- 本机实测：7-inch-display-screen（Keil `.uvprojx`，80 个 C TU，含 emWin/UCOS/HAL），
  8321 节点 / 4488 条调用边 / 241 文件，**约 16 秒**（8 worker）。
- 成本主要来自 clang 解析头文件；`--exclude` 第三方、先索引子集最有效。
- `--jobs` 默认 CPU 数（上限 8）；机器核少时解析会慢。
- 增量：改 `.cpp` 只重解析该 TU；改头文件会重解析依赖它的 TU（可能很多，属正常）。
- 大仓库建议：
  1. 先 `--exclude "third_party/*" --exclude "*/generated/*"`；
  2. 先索引核心 `src`/`include`；
  3. 用 `context`/`path` 验证价值，再逐步放开。

---

## 11. 安全与合规

- Python 工作进程加载 libclang 读取源码。默认不执行编译数据库中的命令。显式传入 `--gcc-driver` 可运行指定的可信编译器进行探测。
- 源码片段按需读取。索引、检查点和日志可能包含路径、签名、表达式和诊断，需按项目敏感数据处理。
- 读到 NUL 字节视为密文/二进制并跳过（UTF-16 BOM 源码例外，会先转 UTF-8）；失败的 TU 可能保留旧图，部分解析仍会更新已提取的证据。
- 索引库放在项目内受保护目录，静态时同样受 DLP 保护；不要复制到普通盘或提交到 Git。
- MCP 服务只监听 stdio，不开放端口。

---

## 12. 附录：完整 CLI

```text
python -m cppgraph init    [--project P] [--compile-db D] [--keil] [--uvprojx FILE] [--target NAME]
                           [--auto] [--source-encoding ENC] [--force] [--index]
                           [--sample FILE] [--exclude GLOB ...] [--max-file-mb MB] [--jobs N]
python -m cppgraph uninit  [path] [--project P] [--yes]
python -m cppgraph index   [--project P] [--compile-db D] [--db DB] [--jobs N]
                           [--source-encoding ENC] [--extra-source GLOB]
                           [--force] [--exclude GLOB ...] [--max-file-mb MB] [--quiet] [--log [FILE]]
                           (reads .cppgraph/config.json when flags are omitted)
python -m cppgraph sources add|list|remove ...
python -m cppgraph check   [--project P] [--sample FILE] [--compile-db D] [--python PY] [--db DB]
python -m cppgraph status  [--project P] [--db DB]
python -m cppgraph files   [--limit N] [--project P] [--db DB]
python -m cppgraph search  QUERY [--limit N] [--project P] [--db DB]
python -m cppgraph show    [SYMBOL] [--file F] [--start N] [--end N] [--project P] [--db DB]
python -m cppgraph callers SYMBOL [--depth N] [--limit N] [--project P] [--db DB]
python -m cppgraph callees SYMBOL [--depth N] [--limit N] [--project P] [--db DB]
python -m cppgraph tree    SYMBOL [--direction callees|callers] [--depth N]
                           [--max-nodes N] [--project P] [--db DB]
python -m cppgraph path    FROM TO [--max-paths N] [--max-depth N] [--project P] [--db DB]
python -m cppgraph impact  SYMBOL [--depth N] [--limit N] [--project P] [--db DB]
python -m cppgraph implementations SYMBOL [--project P] [--db DB]
python -m cppgraph affected [FILES...] [--tests-only] [--project P] [--db DB]
python -m cppgraph change-impact --diff FILE [--project P] [--db DB] [--depth N]
                              [--limit N] [--max-symbols N] [--format text|json] [--output FILE]
python -m cppgraph cycles   [--limit N] [--project P] [--db DB]
python -m cppgraph unresolved [--limit N] [--tu TU] [--file FILE] [--project P] [--db DB]
python -m cppgraph references SYMBOL [--limit N] [--cursor N] [--project P] [--db DB]
python -m cppgraph ast [SYMBOL] [--file FILE] [--line N] [--column N] [--depth N] [--limit N]
                           [--project P] [--db DB]
python -m cppgraph declarations SYMBOL [--project P] [--db DB]
python -m cppgraph type-definition SYMBOL [--project P] [--db DB]
python -m cppgraph type-hierarchy CLASS [--depth N] [--limit N] [--project P] [--db DB]
python -m cppgraph context QUERY [--max-files N] [--max-tokens N] [--project P] [--db DB]
                           (alias of context; takes multiple words)
python -m cppgraph mcp reload    [--client claude|codex|dsh|all] [--python PY] [--db DB] [--print]
python -m cppgraph mcp uninstall [--client claude|codex|dsh|all] [--yes]
python -m cppgraph watch   --project P [--compile-db D] [--interval S] [--exclude GLOB ...]
python -m cppgraph keil    --project P [--uvprojx FILE] [--target NAME] [--out FILE] [--print]
python -m cppgraph doctor  [--project P] [--sample FILE] [--compile-db D] [--python PY] [--db DB]
python -m cppgraph version
```

---

## 13. 附录：目录与默认值

```text
CodeReview/
  cppgraph/
    compdb.py       compile_commands.json 解析与参数归一化
    keil.py         .uvprojx → compile_commands.json（Keil 工程）
    project.py      init/config.json、项目根/编译库/样例解析
    extract.py      libclang AST → 节点/边/includes
    store.py        SQLite/FTS5、图查询、虚函数族、调用路径
    indexer.py      发现、并行、增量、watch
    query.py        所有查询的渲染
    mcp_server.py   零依赖 stdio MCP
    install_clients.py  Claude/Codex/DSH 配置
    doctor.py       环境/解密/解析自检
    cli.py          命令行入口
  scripts/
    setup.ps1 / setup.cmd    非交互一键脚本
    wizard.ps1 / wizard.cmd  交互式配置向导
  一键配置.cmd               双击入口（调用 wizard）
  tests/            单元/集成测试（含 tiny_cpp / keil_demo fixture）
  docs/USAGE.md     本文
```

| 默认项 | 值 |
|---|---|
| 索引库 | `<project>/.cppgraph/graph.db` |
| 单文件上限 | 2 MB |
| 并行度 | `min(CPU, 8)` |
| 默认排除 | `build`、`out`、`third_party`、`external`、`vendor`、`node_modules`、`.venv` 等 |
| MCP 协议 | stdio，newline-delimited JSON-RPC 2.0 |
| 查询预算 | `context` 默认 12000 tokens（约 4 字符/token） |

---

## 14. 一键脚本

位置：`scripts\setup.ps1`；`scripts\setup.cmd` 是包装器（自动带 `-ExecutionPolicy Bypass`）。
脚本把「装依赖 → 找 compile_commands → doctor 自检 → 建索引 → MCP 自测 → 写客户端配置」
串起来。

### 14.1 典型用法

```cmd
:: 只打印三客户端配置（默认，不写任何配置）
scripts\setup.cmd -Project D:\proj -Clients print

:: 真正写入 Claude/Codex/DSH 配置
scripts\setup.cmd -Project D:\proj -Clients all -Yes

:: 先看会执行哪些命令，不做任何修改
scripts\setup.cmd -Project D:\proj -DryRun

:: 指定被 DLP 放行的 Python、离线 wheels、自动生成 compile DB
scripts\setup.cmd -Project D:\proj -Python "C:\path\python.exe" ^
  -Wheels .\wheels -GenerateCompileDb

:: 只索引核心目录、排除第三方、自定义索引路径
scripts\setup.cmd -Project D:\proj -CompileDb D:\proj\build ^
  -Exclude "Drivers/*" -Exclude "*/generated/*" ^
  -IndexDb D:\proj\.cppgraph\graph.db -Jobs 4

:: Keil 工程：从 .uvprojx 生成编译库后继续
scripts\setup.cmd -Project D:\proj -Keil -Clients print

:: Keil 指定的工程文件 / target
scripts\setup.cmd -Project D:\proj -Keil ^
  -Uvprojx D:\proj\USER\STemWin.uvprojx -Target "STemWin MCULCD"
```

### 14.2 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `-Project` | 当前目录 | 工程根目录 |
| `-CompileDb` | 自动查找 | `compile_commands.json` 或其 build 目录 |
| `-GenerateCompileDb` | 关 | 找不到时运行 CMake 生成（需要 cmake 能读源码） |
| `-BuildDir` | `<project>\build` | 配合 `-GenerateCompileDb` |
| `-Keil` | 关 | 找不到 compile DB 时从 `.uvprojx` 生成 |
| `-Uvprojx` | 自动查找 | Keil 工程文件路径 |
| `-Target` | 第一个有源文件的 target | Keil target 名称 |
| `-Python` | PATH 上的 python | 必须是加密机上被 DLP 放行的解释器 |
| `-IndexDb` | `<project>\.cppgraph\graph.db` | 索引路径（注意不是 `-Db`，避免与 PowerShell 公共参数别名冲突） |
| `-Jobs` | 0 | 0 表示用程序默认（CPU 数，上限 8） |
| `-Force` | 关 | 强制全量重解析 |
| `-Exclude` | 空 | 额外排除 glob，可重复 |
| `-MaxFileMB` | 2.0 | 单文件大小上限 |
| `-Sample` | 自动选第一个源文件 | 用于解密/解析自检的文件 |
| `-Clients` | `print` | `none`/`print`/`claude`/`codex`/`dsh`/`all` |
| `-Yes` | 关 | 写客户端配置时跳过确认 |
| `-Wheels` | 空 | 离线 wheel 目录（`--no-index --find-links`） |
| `-SkipInstall` | 关 | 跳过 libclang/editable 安装检查 |
| `-SkipDoctor` | 关 | 跳过自检 |
| `-SkipIndex` | 关 | 跳过建索引 |
| `-SkipMcpProbe` | 关 | 跳过 MCP stdio 自测 |
| `-Watch` | 关 | 索引完成后进入轮询同步（阻塞，Ctrl+C 退出） |
| `-Interval` | 5 | watch 轮询秒数 |
| `-DryRun` | 关 | 只打印命令，不做任何修改 |
| `-ForceContinue` | 关 | doctor/MCP 自测失败时仍继续（不建议） |

### 14.3 脚本做了什么

1. 解析并校验 Python（≥ 3.11），打印真实 `sys.executable`。
2. 解析 compile DB；没有时：`-Keil` 从 `.uvprojx` 生成，`-GenerateCompileDb` 运行 CMake。
3. 从 compile DB 里选一个真实源文件（也可以用 `-Sample` 指定）。
4. 检查 libclang；缺失则 `pip install libclang`（或离线 `-Wheels`）。
5. 检查 `cppgraph` 是否能在**工程目录**里 import；不能则做 editable 安装。
   > 这一步很关键：MCP 客户端从任意工作目录启动 `-m cppgraph.mcp_server`，
   > 包必须已安装（editable 即可）。
6. 运行 `doctor`，检查：libclang 加载、`NUL bytes: 0`、`parse: OK`、索引目录可写；
   有问题默认停止（`-ForceContinue` 可强行继续）。
7. 运行 `index`，打印摘要，再跑 `status`。
8. 用两行 JSON 和 MCP 服务做 stdio 握手，确认 `tools/list` 返回 `cppgraph_path`。
9. 按 `-Clients` 打印或写入客户端配置（默认只打印）。
10. 可选 `-Watch` 进入轮询同步。

退出码：成功 `0`，任一步失败 `1`。

### 14.4 安全默认

- 默认 `-Clients print`，**不会写任何客户端配置**。
- `-Clients claude` 会写 `<project>\.mcp.json`；`codex` 会写 `~/.codex/config.toml`；
  `dsh` 会写 `$DSH_HOME/cordis.patch.yml` 和 `AGENTS.md`；`all` 三者都写。
- 写入前会提示确认；`-Yes` 跳过确认（适合无人值守/批处理）。
- `-DryRun` 只打印命令，不安装、不索引、不写配置。
- 脚本只启动 `python.exe` 和（可选）`cmake`；不调用 clang/git/rg 等可能被 DLP 拦截的程序。

### 14.5 PowerShell 版本说明

`.cmd` 包装器使用系统自带的 Windows PowerShell 5.1。脚本已针对 5.1 的原生 stderr
行为做了兼容（索引器的进度输出不会被误判为致命错误）。如果执行策略被限制，直接用
`.cmd` 即可；它内部使用 `-ExecutionPolicy Bypass`。

---

## 15. 交互式配置向导

位置：根目录 `一键配置.cmd`（调用 `scripts\wizard.ps1`）；`scripts\wizard.cmd` 是等价入口。

### 15.1 启动方式

- 双击 `一键配置.cmd`；
- 把项目文件夹拖到 `一键配置.cmd` 上（路径会作为第一个参数）；
- 命令行：`一键配置.cmd -Project D:\proj`；
- 高级/自动化：`powershell -File scripts\wizard.ps1 -Project D:\proj -Defaults`。

向导会显示中文提示，按回车使用方括号里的默认值。`Ctrl+C` 退出。

### 15.2 六个问题

1. **代码目录**：拖入或粘贴项目路径；如果拖的是 `.uvprojx` 文件，会自动取它的上两级作为项目根。
2. **Python**：自动找 `python` 并显示真实 `sys.executable`；直接回车使用，或输入被 DLP 放行的完整路径。
3. **编译信息**：
   - 已有 `compile_commands.json` → 默认直接使用；
   - 没有但发现 Keil `.uvprojx` → 默认自动生成；
   - 没有但发现 `CMakeLists.txt` → 默认用 CMake 生成；
   - 都没有 → 要求手动输入 JSON 路径，或退出并让开发同事提供。
4. **索引**：已有索引时选择“快速更新 / 全部重建 / 跳过”；没有索引时默认立即建立。
5. **客户端**：
   1. 只打印配置（默认，不写文件）
   2. 全部写入（Claude + Codex + DSH）
   3. 只写 Claude Code
   4. 只写 Codex
   5. 只写 DeepSeek Harness
   6. 跳过
6. **确认**：显示项目/Python/编译信息/索引/客户端的摘要，确认后调用 `scripts\setup.ps1`。

### 15.3 安全默认

- 默认只打印配置，**不修改任何客户端**；选 2/3/4/5 才会写。
- 写入前会显示将修改的文件，并做最终确认。
- 日志写在工具目录的 `wizard-log-*.txt`，失败时把最后几行或日志发给开发同事。
- 不使用 `%TEMP%` 暂存源码；所有读取都在 `python.exe` 进程内完成。

### 15.4 向导背后做了什么

1. 解析/生成编译信息（Keil `.uvprojx` 或 CMake）。
2. 调用 `scripts\setup.ps1`，参数与手动脚本一致：
   - `-CompileDb` / `-Keil` / `-GenerateCompileDb`
   - `-Force`（全部重建）/ `-SkipIndex`
   - `-Clients ...`，写入时加 `-Yes`
3. `setup.ps1` 再执行 doctor → index → status → MCP probe → 客户端配置。
4. 返回成功/失败；失败时保留日志。

### 15.5 高级用法

- 只用默认答案（适合自动化/冒烟测试，不写客户端、不暂停）：
  ```cmd
  powershell -File scripts\wizard.ps1 -Project D:\proj -Defaults
  ```
- 已指定项目，跳过第一个问题：
  ```cmd
  "一键配置.cmd" "D:\proj"
  ```
- 不需要最后“按回车关闭窗口”：
  ```cmd
  powershell -File scripts\wizard.ps1 -Project D:\proj -NoPause
  ```

### 15.6 常见问题

- **拖上去窗口一闪而过**：从 cmd 运行 `一键配置.cmd`，看完整报错。
- **找不到 Python**：输入 graphify 实际使用的 `python.exe` 完整路径；不要用 Windows Store 别名。
- **没有编译信息**：让开发同事提供 `compile_commands.json`，或 Keil 的 `.uvprojx`，或 CMake 工程。
- **客户端没看到 cppgraph**：确认写入的是被放行 Python 的完整路径，然后重启客户端；
  Claude 的 `.mcp.json` 是**项目级**，要在该项目目录启动 Claude Code。
- **索引后查询为空**：先 `cppgraph status` 看 `stale files`；叶子函数下游为空是正常的。


## 提取版本 25 的使用说明

旧索引需用原构建配置重新运行 `cppgraph index`。命名目标例如 `cppgraph index --target debug --compile-db build/debug`，另需重复原有筛选和编码等参数。只支持同提取版本增量更新。

提取版本 25 为调用边的主键补上 `col`：同一个 caller 在同一行多次调用同一 callee 时不再合并，每个调用点都会保留。`callers` / `callees` 按调用点统计；每个符号默认预览 3 个位置，`--site-limit 0` 看全部，`--caller` / `--callee` 可下钻到单个节点。

`Project parse success rate` 表示项目解析成功比例。系统头诊断、明确的未知内建诊断，以及 note 证明来自同名 `__*` 宏展开（例如 CMSIS `__DMB` 展开成 `__dmb`）的 ARM 内建诊断，按工具链告警统计，原始严重性仍可查。其他仅以双下划线开头的项目标识符不自动降级。

变更影响报告按文件批量查询符号。每个符号的 `changed_lines` 最多列出前 256 行，完整范围见 `changed_line_ranges`，总数和截断标记见 `changed_line_count` 与 `changed_lines_truncated`。MCP 预算不足时检查 `truncated` 和 `incomplete_units`，必要时用 CLI 导出完整 JSON。
