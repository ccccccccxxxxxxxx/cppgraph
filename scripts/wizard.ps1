# cppgraph interactive setup wizard.
# Saved as UTF-8 with BOM so Windows PowerShell 5.1 reads the Chinese prompts.
#
#   Double-click ..\一键配置.cmd, or drag a project folder onto it.
#   Advanced: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\wizard.ps1 -Project D:\proj

[CmdletBinding()]
param(
    [string]$Project = "",
    [string]$Python = "",
    [switch]$Defaults,
    [switch]$NoPause
)

$ErrorActionPreference = "Stop"
$script:Defaults = [bool]$Defaults
$ToolRoot = Split-Path -Parent $PSScriptRoot
$Setup = Join-Path $PSScriptRoot "setup.ps1"
$script:LogPath = ""
$script:Transcript = $false
$ExitCode = 1

try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch { }

function Write-Banner {
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  cppgraph 配置向导" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "这个向导会一步步帮你："
    Write-Host "  1. 选择代码目录"
    Write-Host "  2. 确认 Python"
    Write-Host "  3. 准备编译信息（compile_commands.json）"
    Write-Host "  4. 建立调用图索引"
    Write-Host "  5. 连接 Claude Code / Codex / DeepSeek Harness"
    Write-Host "  6. 确认后执行"
    Write-Host ""
    Write-Host "直接回车 = 使用方括号里的默认值。任何时候按 Ctrl+C 可退出。" -ForegroundColor DarkGray
    Write-Host "如果缺少 libclang，向导会尝试自动安装。" -ForegroundColor DarkGray
    Write-Host ""
}

function Write-Step([int]$Number, [string]$Title) {
    Write-Host ""
    Write-Host ("[" + $Number + "/6] " + $Title) -ForegroundColor Cyan
}

function Ask-Text([string]$Prompt, [string]$Default) {
    if ($script:Defaults) { return $Default }
    $suffix = ""
    if ($Default) { $suffix = " [" + $Default + "]" }
    $answer = Read-Host ($Prompt + $suffix)
    if ($null -eq $answer -or $answer.Trim() -eq "") { return $Default }
    return $answer.Trim().Trim('"')
}

function Ask-YesNo([string]$Prompt, [bool]$Default = $true) {
    if ($script:Defaults) { return $Default }
    while ($true) {
        $suffix = if ($Default) { " [Y/n]" } else { " [y/N]" }
        $answer = Read-Host ($Prompt + $suffix)
        if ($null -eq $answer -or $answer.Trim() -eq "") { return $Default }
        $value = $answer.Trim().ToLowerInvariant()
        if ($value -in @("y", "yes", "是", "好", "对")) { return $true }
        if ($value -in @("n", "no", "否", "不")) { return $false }
        Write-Host "请输入 y 或 n，或直接回车使用默认值。" -ForegroundColor Yellow
    }
}

function Ask-Choice([string]$Prompt, [string[]]$Options, [int]$Default = 1) {
    if ($script:Defaults) { return $Default }
    Write-Host $Prompt
    for ($i = 0; $i -lt $Options.Count; $i++) {
        Write-Host ("  " + ($i + 1) + ". " + $Options[$i])
    }
    while ($true) {
        $answer = Read-Host ("选择 [1-" + $Options.Count + "，默认 " + $Default + "]")
        if ($null -eq $answer -or $answer.Trim() -eq "") { return $Default }
        $n = 0
        if ([int]::TryParse($answer.Trim(), [ref]$n) -and $n -ge 1 -and $n -le $Options.Count) {
            return $n
        }
        Write-Host ("请输入 1 到 " + $Options.Count + " 之间的数字。") -ForegroundColor Yellow
    }
}

function Resolve-ProjectPath([string]$Value) {
    $Value = $Value.Trim().Trim('"')
    if (-not $Value) { return "" }
    $p = [System.IO.Path]::GetFullPath($Value)
    if (Test-Path -LiteralPath $p -PathType Leaf) {
        if ($p -match '\.uvprojx$') {
            # A dragged USER\Project.uvprojx: use the project root above USER.
            $p = Split-Path (Split-Path $p -Parent) -Parent
        } else {
            $p = Split-Path $p -Parent
        }
    }
    return $p
}

function Find-CompileDb([string]$ProjectPath) {
    $common = @(
        (Join-Path $ProjectPath "compile_commands.json"),
        (Join-Path (Join-Path $ProjectPath "build") "compile_commands.json")
    )
    foreach ($c in $common) {
        if (Test-Path -LiteralPath $c -PathType Leaf) { return $c }
    }
    $found = Get-ChildItem -LiteralPath $ProjectPath -Recurse -Depth 3 -Filter "compile_commands.json" -File -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($found) { return $found.FullName }
    return ""
}

function Find-Keil([string]$ProjectPath) {
    $found = Get-ChildItem -LiteralPath $ProjectPath -Recurse -Depth 4 -Filter "*.uvprojx" -File -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($found) { return $found.FullName }
    return ""
}

function Invoke-Showing([scriptblock]$Command) {
    # Native stderr becomes an ErrorRecord under Windows PowerShell 5.1 and
    # prints an alarming CategoryInfo block.  Print the message as plain text.
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Command 2>&1 | ForEach-Object {
            if ($_ -is [System.Management.Automation.ErrorRecord]) {
                Write-Host $_.Exception.Message
            } else {
                Write-Host $_
            }
        }
    } finally {
        $ErrorActionPreference = $oldEap
    }
}

function Invoke-Wizard {
    Write-Banner

    # ---------------------------------------------------------------- 1. project
    Write-Step 1 "选择代码目录"
    if (-not $Project) {
        if ($script:Defaults) {
            $Project = (Get-Location).Path
        } else {
            Write-Host "把项目文件夹拖到这个窗口，或粘贴完整路径。"
            Write-Host ("直接回车使用当前目录：" + (Get-Location).Path) -ForegroundColor DarkGray
            $Project = Ask-Text "项目路径" (Get-Location).Path
        }
    }
    $Project = Resolve-ProjectPath $Project
    while (-not (Test-Path -LiteralPath $Project -PathType Container)) {
        if ($script:Defaults) { throw ("项目目录不存在: " + $Project) }
        Write-Host "目录不存在，请重新输入。" -ForegroundColor Yellow
        $Project = Ask-Text "项目路径" ""
        if (-not $Project) { throw "未选择项目目录" }
        $Project = Resolve-ProjectPath $Project
    }
    Write-Host ("已选择: " + $Project) -ForegroundColor Green

    # ----------------------------------------------------------------- 2. python
    Write-Step 2 "确认 Python"
    if (-not $Python) {
        $cmd = Get-Command python -ErrorAction SilentlyContinue
        if ($cmd) {
            $Python = if ($cmd.Source) { $cmd.Source } else { $cmd.Path }
        }
    }
    if ($Python) {
        $Python = $Python.Trim().Trim('"')
        try {
            $real = (& $Python -c "import sys; print(sys.executable)" 2>$null | Out-String).Trim()
            if ($LASTEXITCODE -eq 0 -and $real) { $Python = $real }
        } catch { }
    }
    if (-not $script:Defaults) {
        $shown = if ($Python) { $Python } else { "(未找到)" }
        Write-Host ("找到: " + $shown)
        $entered = Ask-Text "直接回车使用它；要换请输入 python.exe 的完整路径" $Python
        if ($entered) { $Python = $entered.Trim().Trim('"') }
    }
    while (-not $Python -or -not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        if ($script:Defaults) { throw "找不到 python.exe，请用 -Python 指定" }
        Write-Host "找不到这个 python.exe。" -ForegroundColor Yellow
        $Python = Ask-Text "请输入被 DLP 放行的 python.exe 完整路径" ""
        $Python = $Python.Trim().Trim('"')
        if (-not $Python) { throw "未选择 Python" }
    }
    $ver = (& $Python -c "import sys; print('%d.%d' % sys.version_info[:2])" | Out-String).Trim()
    if ([version]$ver -lt [version]"3.11") {
        throw ("Python 版本太旧: " + $ver + "，需要 3.11 或更高")
    }
    if ($Python -match 'WindowsApps') {
        Write-Host "注意：这像是 Windows Store 的 python 别名，可能没有解密权限。" -ForegroundColor Yellow
    }
    Write-Host ("Python: " + $Python + " (" + $ver + ")") -ForegroundColor Green

    # -------------------------------------------------------- 3. compile database
    Write-Step 3 "准备编译信息（compile_commands.json）"
    $CompileDb = Find-CompileDb $Project
    $KeilFile = Find-Keil $Project
    $HasCMake = Test-Path -LiteralPath (Join-Path $Project "CMakeLists.txt") -PathType Leaf
    $BuildMode = ""

    if ($CompileDb) {
        if ($script:Defaults) {
            $BuildMode = "existing"
        } else {
            Write-Host ("找到编译信息: " + $CompileDb) -ForegroundColor Green
            if (Ask-YesNo "直接使用它？" $true) {
                $BuildMode = "existing"
            } elseif ($KeilFile -and (Ask-YesNo "要从 Keil 工程重新生成吗？" $true)) {
                $BuildMode = "keil-regen"
            } else {
                $BuildMode = "manual"
            }
        }
    } else {
        if ($KeilFile) {
            Write-Host ("没有 compile_commands.json，但发现 Keil 工程: " + $KeilFile) -ForegroundColor Yellow
            if ($script:Defaults -or (Ask-YesNo "自动生成编译信息？" $true)) {
                $BuildMode = "keil"
            } else {
                $BuildMode = "manual"
            }
        } elseif ($HasCMake) {
            Write-Host "发现 CMakeLists.txt，但没有 compile_commands.json。" -ForegroundColor Yellow
            if ($script:Defaults -or (Ask-YesNo "用 CMake 生成编译信息？" $true)) {
                if (-not (Get-Command cmake -ErrorAction SilentlyContinue)) {
                    Write-Host "没有找到 cmake，无法自动生成。" -ForegroundColor Red
                    $BuildMode = "manual"
                } else {
                    $BuildMode = "cmake"
                }
            } else {
                $BuildMode = "manual"
            }
        } else {
            Write-Host "没有找到 compile_commands.json，也没有发现 Keil .uvprojx 或 CMakeLists.txt。" -ForegroundColor Red
            Write-Host "请让开发同事提供 compile_commands.json，或把项目路径换成源码根目录。"
            $BuildMode = "manual"
        }
    }

    if ($BuildMode -eq "manual") {
        if ($script:Defaults) { throw "没有可用的编译信息" }
        Write-Host "请输入一个 compile_commands.json 的完整路径；直接回车退出。"
        $manual = Ask-Text "compile_commands.json 路径" ""
        if (-not $manual) { throw "未提供编译信息" }
        $manual = $manual.Trim().Trim('"')
        if (-not (Test-Path -LiteralPath $manual -PathType Leaf)) {
            throw ("文件不存在: " + $manual)
        }
        $CompileDb = [System.IO.Path]::GetFullPath($manual)
        $BuildMode = "existing"
    }

    switch ($BuildMode) {
        "existing" { Write-Host ("编译信息: " + $CompileDb) -ForegroundColor Green }
        "keil" { Write-Host ("编译信息: 从 Keil 工程生成（" + $KeilFile + "）") -ForegroundColor Green }
        "keil-regen" { Write-Host ("编译信息: 重新从 Keil 工程生成（" + $KeilFile + "）") -ForegroundColor Green }
        "cmake" { Write-Host "编译信息: 用 CMake 生成" -ForegroundColor Green }
    }

    # ---------------------------------------------------------------- 4. index
    Write-Step 4 "建立调用图索引"
    $DbPath = Join-Path (Join-Path $Project ".cppgraph") "graph.db"
    $IndexMode = "update"
    if (Test-Path -LiteralPath $DbPath -PathType Leaf) {
        if ($script:Defaults) {
            $IndexMode = "update"
        } else {
            $choice = Ask-Choice "发现已有索引。怎么处理？" @(
                "快速更新（推荐，几秒）",
                "全部重建（较慢，几十秒到几分钟）",
                "跳过"
            ) 1
            switch ($choice) {
                1 { $IndexMode = "update" }
                2 { $IndexMode = "force" }
                3 { $IndexMode = "skip" }
            }
        }
    } else {
        if ($script:Defaults -or (Ask-YesNo "还没有索引。现在建立？" $true)) {
            $IndexMode = "update"
        } else {
            $IndexMode = "skip"
        }
    }
    switch ($IndexMode) {
        "update" { Write-Host "索引: 快速更新" -ForegroundColor Green }
        "force" { Write-Host "索引: 全部重建" -ForegroundColor Green }
        "skip" { Write-Host "索引: 跳过" -ForegroundColor Yellow }
    }

    # --------------------------------------------------------------- 5. clients
    Write-Step 5 "连接 AI 工具"
    $choice = 1
    if (-not $script:Defaults) {
        $choice = Ask-Choice "要连接哪些工具？" @(
            "只打印配置，不修改（推荐第一次）",
            "全部写入：Claude Code + Codex + DeepSeek Harness",
            "只写 Claude Code",
            "只写 Codex",
            "只写 DeepSeek Harness",
            "跳过"
        ) 1
    }
    $Clients = "print"
    $WriteConfigs = $false
    switch ($choice) {
        1 { $Clients = "print"; $WriteConfigs = $false }
        2 { $Clients = "all"; $WriteConfigs = $true }
        3 { $Clients = "claude"; $WriteConfigs = $true }
        4 { $Clients = "codex"; $WriteConfigs = $true }
        5 { $Clients = "dsh"; $WriteConfigs = $true }
        6 { $Clients = "none"; $WriteConfigs = $false }
    }
    if ($WriteConfigs) {
        Write-Host "将写入客户端配置：" -ForegroundColor Yellow
        if ($Clients -in @("all", "claude")) {
            Write-Host ("  Claude Code: " + (Join-Path $Project ".mcp.json"))
        }
        if ($Clients -in @("all", "codex")) {
            Write-Host ("  Codex: " + (Join-Path $HOME ".codex\config.toml"))
        }
        if ($Clients -in @("all", "dsh")) {
            Write-Host ("  DeepSeek Harness: " + (Join-Path $HOME ".dsh\cordis.patch.yml"))
            Write-Host "  （需要先装 dsh 的 MCP 插件：dsh plugin --profile <profile> add @deepseek-ai/dsh-mcp-client）" -ForegroundColor DarkGray
        }
    } elseif ($Clients -eq "print") {
        Write-Host "只打印配置，不修改客户端。" -ForegroundColor Green
    } else {
        Write-Host "跳过客户端配置。" -ForegroundColor Yellow
    }

    # ---------------------------------------------------------------- 6. confirm
    Write-Step 6 "确认"
    $buildText = switch ($BuildMode) {
        "existing" { "使用现有: " + $CompileDb }
        "keil" { "从 Keil 工程生成" }
        "keil-regen" { "从 Keil 工程重新生成" }
        "cmake" { "用 CMake 生成" }
    }
    $indexText = switch ($IndexMode) {
        "update" { "快速更新" }
        "force" { "全部重建" }
        "skip" { "跳过" }
    }
    $clientText = switch ($Clients) {
        "print" { "只打印配置" }
        "all" { "全部写入" }
        "claude" { "写入 Claude Code" }
        "codex" { "写入 Codex" }
        "dsh" { "写入 DeepSeek Harness" }
        "none" { "跳过" }
    }
    Write-Host ("  项目:     " + $Project)
    Write-Host ("  Python:   " + $Python)
    Write-Host ("  编译信息: " + $buildText)
    Write-Host ("  索引:     " + $indexText)
    Write-Host ("  客户端:   " + $clientText)
    if ($IndexMode -eq "skip" -and $WriteConfigs) {
        Write-Host "  注意：跳过索引时，客户端可能查不到结果。" -ForegroundColor Yellow
    }
    if (-not (Ask-YesNo "开始执行？" $true)) {
        Write-Host "已取消。" -ForegroundColor Yellow
        return 0
    }

    # ------------------------------------------------------------------- run
    if ($BuildMode -eq "keil-regen") {
        Write-Host ""
        Write-Host "正在从 Keil 工程生成编译信息..."
        $outDb = Join-Path (Join-Path $Project ".cppgraph") "compile_commands.json"
        Invoke-Showing { & $Python -m cppgraph keil --project $Project --out $outDb }
        $keilCode = $LASTEXITCODE
        if ($keilCode -ne 0) { throw "Keil 编译信息生成失败" }
        $CompileDb = $outDb
    }

    $setupArgs = @("-Project", $Project, "-Python", $Python)
    switch ($BuildMode) {
        "existing" { $setupArgs += @("-CompileDb", $CompileDb) }
        "keil-regen" { $setupArgs += @("-CompileDb", $CompileDb) }
        "keil" { $setupArgs += "-Keil" }
        "cmake" { $setupArgs += "-GenerateCompileDb" }
    }
    if ($IndexMode -eq "force") { $setupArgs += "-Force" }
    if ($IndexMode -eq "skip") { $setupArgs += "-SkipIndex" }
    $setupArgs += @("-Clients", $Clients)
    if ($WriteConfigs) { $setupArgs += "-Yes" }

    Write-Host ""
    if ($IndexMode -ne "skip") {
        Write-Host "正在建立索引；大型项目首次索引可能需要几分钟，请勿关闭窗口。" -ForegroundColor DarkGray
    }
    Write-Host "开始执行..." -ForegroundColor Cyan
    # Pipe child output to the host: a bare call would be captured by the
    # function's return value and the user would see nothing.
    Invoke-Showing { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Setup @setupArgs }
    $code = $LASTEXITCODE

    Write-Host ""
    if ($code -eq 0) {
        Write-Host "完成！" -ForegroundColor Green
        Write-Host ("索引位置: " + $DbPath)
        if ($WriteConfigs) {
            Write-Host "请重启 Claude Code / Codex / dsh，然后对 AI 说："
        } elseif ($Clients -eq "print") {
            Write-Host "配置已在上面打印。要真正写入请重新运行向导，选择 2/3/4/5。"
        }
        Write-Host '  "用 cppgraph_path 查 main 到 GUI_Init 的调用链"'
        Write-Host '  "用 cppgraph_callers 查 KeyScan_3X7 的调用者"'
    } else {
        Write-Host ("执行失败（退出码 " + $code + "）。") -ForegroundColor Red
        if ($script:LogPath) { Write-Host ("日志: " + $script:LogPath) }
        Write-Host "常见原因："
        Write-Host "  - Python 没有解密权限（doctor 显示 NUL bytes）"
        Write-Host "  - 编译信息文件不对（compile_commands.json）"
        Write-Host "  - 没有安装 libclang"
        Write-Host "请把本窗口最后几行或日志发给开发同事。"
    }
    return $code
}

try {
    $script:LogPath = Join-Path $ToolRoot ("wizard-log-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".txt")
    try {
        Start-Transcript -Path $script:LogPath -Force | Out-Null
        $script:Transcript = $true
    } catch {
        $script:LogPath = ""
    }

    $ExitCode = Invoke-Wizard
} catch {
    Write-Host ""
    Write-Host ("出错了: " + $_.Exception.Message) -ForegroundColor Red
    if ($script:LogPath) { Write-Host ("日志: " + $script:LogPath) }
    Write-Host "请把本窗口最后几行或日志发给开发同事。" -ForegroundColor Yellow
    $ExitCode = 1
} finally {
    if ($script:Transcript) {
        try { Stop-Transcript | Out-Null } catch { }
    }
    if (-not $script:Defaults -and -not $NoPause) {
        Write-Host ""
        try { Read-Host "按回车关闭窗口" | Out-Null } catch { }
    }
}

exit $ExitCode
