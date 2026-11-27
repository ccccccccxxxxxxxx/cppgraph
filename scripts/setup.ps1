# cppgraph one-shot setup for Windows.
# ASCII-only on purpose: Windows PowerShell 5.1 reads UTF-8 without BOM as ANSI.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1 ^
#     -Project D:\proj -CompileDb D:\proj\build -Clients print
#
# Defaults are safe: no client config is written unless -Clients claude|codex|dsh|all
# is given (and confirmed, or -Yes). Use -DryRun to print every command.

[CmdletBinding()]
param(
    [string]$Project = (Get-Location).Path,
    [string]$CompileDb = "",
    [string]$Python = "",
    [int]$Jobs = 0,
    [string]$IndexDb = "",
    [switch]$Force,
    [string[]]$Exclude = @(),
    [double]$MaxFileMB = 2.0,
    [string]$Sample = "",
    [ValidateSet("none", "print", "claude", "codex", "dsh", "all")]
    [string]$Clients = "print",
    [switch]$Yes,
    [switch]$Watch,
    [double]$Interval = 5.0,
    [string]$Wheels = "",
    [switch]$SkipInstall,
    [switch]$SkipDoctor,
    [switch]$SkipIndex,
    [switch]$SkipMcpProbe,
    [switch]$GenerateCompileDb,
    [string]$BuildDir = "",
    [switch]$Keil,
    [string]$Uvprojx = "",
    [string]$Target = "",
    [switch]$DryRun,
    [switch]$ForceContinue
)

$ErrorActionPreference = "Stop"
$script:StepNo = 0

function Write-Step([string]$Message) {
    $script:StepNo++
    Write-Host ""
    Write-Host ("[" + $script:StepNo + "] " + $Message) -ForegroundColor Cyan
}
function Write-Ok([string]$Message) { Write-Host ("    OK: " + $Message) -ForegroundColor Green }
function Write-Warn([string]$Message) { Write-Host ("    WARN: " + $Message) -ForegroundColor Yellow }

function Format-Arg([string]$Value) {
    if ($Value -match '[\s"]') {
        return '"' + ($Value -replace '"', '\"') + '"'
    }
    return $Value
}
function Format-Cmd([string]$Exe, [string[]]$Argv) {
    $parts = @($Exe)
    foreach ($a in $Argv) { $parts += (Format-Arg $a) }
    return ($parts -join " ")
}

function Invoke-Exe {
    param(
        [string]$Exe,
        [string[]]$Argv,
        [switch]$AllowFail,
        [switch]$Stream
    )
    Write-Host ("    > " + (Format-Cmd $Exe $Argv)) -ForegroundColor DarkGray
    if ($DryRun) { return "" }
    # Windows PowerShell 5.1 turns native stderr redirected with 2>&1 into
    # ErrorRecords; with $ErrorActionPreference = 'Stop' that terminates the
    # script on the first progress line.  Keep this invocation tolerant and
    # rely on $LASTEXITCODE.
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($Stream) {
            # Show progress live (the indexer writes its start line to stderr
            # and can run for minutes on a large project).
            & $Exe @Argv 2>&1 | ForEach-Object {
                if ($_ -is [System.Management.Automation.ErrorRecord]) {
                    Write-Host $_.Exception.Message
                } else {
                    Write-Host $_
                }
            }
            $code = $LASTEXITCODE
            $out = ""
        } else {
            $out = & $Exe @Argv 2>&1 | ForEach-Object {
                if ($_ -is [System.Management.Automation.ErrorRecord]) {
                    $_.Exception.Message
                } else {
                    $_
                }
            } | Out-String
            $code = $LASTEXITCODE
        }
    } finally {
        $ErrorActionPreference = $oldEap
    }
    if ($code -ne 0 -and -not $AllowFail) {
        throw ("command failed (exit " + $code + "):`n" + $out)
    }
    return $out
}

function Test-Libclang {
    if ($DryRun) { return $true }
    $code = "import clang.cindex as ci; ci.Config.set_compatibility_check(False); ci.Index.create(); print('libclang-ok')"
    $out = Invoke-Exe -Exe $Python -Argv @("-c", $code) -AllowFail
    return ($out -match "libclang-ok")
}

function Test-CppgraphImport {
    if ($DryRun) { return $true }
    Push-Location $Project
    try {
        $out = Invoke-Exe -Exe $Python -Argv @("-c", "import cppgraph; print(cppgraph.__file__)") -AllowFail
        return ($out -match "cppgraph")
    } finally {
        Pop-Location
    }
}

function Resolve-CompileDb {
    param([string]$Value, [string]$Proj)
    if ($Value) {
        $p = [System.IO.Path]::GetFullPath($Value)
        if (Test-Path -LiteralPath $p -PathType Container) {
            $j = Join-Path $p "compile_commands.json"
            if (Test-Path -LiteralPath $j -PathType Leaf) { return $j }
            throw ("compile_commands.json not found in " + $p)
        }
        if (Test-Path -LiteralPath $p -PathType Leaf) { return $p }
        throw ("compile DB not found: " + $Value)
    }
    $common = @(
        (Join-Path $Proj "compile_commands.json"),
        (Join-Path (Join-Path $Proj "build") "compile_commands.json")
    )
    foreach ($c in $common) {
        if (Test-Path -LiteralPath $c -PathType Leaf) { return $c }
    }
    $found = Get-ChildItem -LiteralPath $Proj -Recurse -Depth 3 -Filter "compile_commands.json" -File -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($found) { return $found.FullName }
    return ""
}

function Select-Sample {
    param([string]$CompileDbPath, [string]$Proj)
    if ($CompileDbPath -and (Test-Path -LiteralPath $CompileDbPath -PathType Leaf)) {
        try {
            $data = Get-Content -Raw -LiteralPath $CompileDbPath | ConvertFrom-Json
            foreach ($entry in $data) {
                $file = [string]$entry.file
                if ($file -notmatch '\.(cpp|cc|cxx|c)$') { continue }
                if (-not [System.IO.Path]::IsPathRooted($file)) {
                    $dir = [string]$entry.directory
                    if (-not $dir) { $dir = Split-Path -Parent $CompileDbPath }
                    $file = Join-Path $dir $file
                }
                if (Test-Path -LiteralPath $file -PathType Leaf) { return $file }
            }
        } catch {
            # fall through to the filesystem search
        }
    }
    $candidate = Get-ChildItem -LiteralPath $Proj -Recurse -File -ErrorAction SilentlyContinue |
        Where-Object {
            ($_.Extension -in ".cpp", ".cc", ".cxx", ".c") -and
            ($_.FullName -notmatch '\\(build|out|third_party|external|vendor|node_modules)\\.*')
        } |
        Select-Object -First 1
    if ($candidate) { return $candidate.FullName }
    return ""
}

$ToolRoot = Split-Path -Parent $PSScriptRoot
$Project = [System.IO.Path]::GetFullPath($Project)
$maxStr = $MaxFileMB.ToString([System.Globalization.CultureInfo]::InvariantCulture)
$intervalStr = $Interval.ToString([System.Globalization.CultureInfo]::InvariantCulture)

if (-not (Test-Path -LiteralPath (Join-Path $ToolRoot "cppgraph") -PathType Container)) {
    throw ("cppgraph package not found under " + $ToolRoot)
}
if (-not (Test-Path -LiteralPath $Project -PathType Container)) {
    throw ("project not found: " + $Project)
}

if (-not $Python) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "python not found on PATH; pass -Python <whitelisted python.exe>" }
    $Python = $cmd.Source
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw ("python not found: " + $Python)
}
try {
    $real = (& $Python -c "import sys; print(sys.executable)" 2>$null | Out-String).Trim()
    if ($LASTEXITCODE -eq 0 -and $real) { $Python = $real }
} catch { }
if ($Python -match 'WindowsApps') {
    Write-Warn "python resolves to the Windows Store alias; pass the real whitelisted python.exe with -Python"
}

$ver = (& $Python -c "import sys; print('%d.%d' % sys.version_info[:2])" | Out-String).Trim()
if ([version]$ver -lt [version]"3.11") {
    throw ("Python " + $ver + " is too old; need >= 3.11")
}

if (-not $IndexDb) { $IndexDb = Join-Path (Join-Path $Project ".cppgraph") "graph.db" }
$IndexDb = [System.IO.Path]::GetFullPath($IndexDb)
if ($Wheels) { $Wheels = [System.IO.Path]::GetFullPath($Wheels) }

Write-Host "cppgraph setup" -ForegroundColor White
Write-Host ("  tool:    " + $ToolRoot)
Write-Host ("  project: " + $Project)
Write-Host ("  python:  " + $Python + " (" + $ver + ")")
Write-Host ("  index:   " + $IndexDb)
if ($DryRun) { Write-Host "  DRY RUN: no changes will be made" -ForegroundColor Yellow }

try {
    Push-Location $ToolRoot

    Write-Step "Resolve compile_commands.json"
    $CompileDb = Resolve-CompileDb -Value $CompileDb -Proj $Project
    if (-not $CompileDb) {
        if ($Keil) {
            Write-Step "Generate compile_commands.json from Keil .uvprojx"
            $keilOut = Join-Path (Join-Path $Project ".cppgraph") "compile_commands.json"
            $argv = @("-m", "cppgraph", "keil", "--project", $Project, "--out", $keilOut)
            if ($Uvprojx) { $argv += @("--uvprojx", [System.IO.Path]::GetFullPath($Uvprojx)) }
            if ($Target) { $argv += @("--target", $Target) }
            $out = Invoke-Exe -Exe $Python -Argv $argv -AllowFail
            Write-Host $out
            if (-not $DryRun -and $LASTEXITCODE -ne 0) { throw "Keil compile DB generation failed" }
            $CompileDb = $keilOut
            if (-not $DryRun -and -not (Test-Path -LiteralPath $CompileDb -PathType Leaf)) {
                throw ("Keil generator did not produce " + $CompileDb)
            }
        } elseif ($GenerateCompileDb) {
            $cmake = Get-Command cmake -ErrorAction SilentlyContinue
            if (-not $cmake) { throw "cmake not found; generate compile_commands.json externally" }
            if (-not $BuildDir) { $BuildDir = Join-Path $Project "build" }
            $BuildDir = [System.IO.Path]::GetFullPath($BuildDir)
            Invoke-Exe -Exe $cmake.Source -Argv @(
                "-S", $Project, "-B", $BuildDir, "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON"
            ) | Write-Host
            $CompileDb = Join-Path $BuildDir "compile_commands.json"
            if (-not $DryRun -and -not (Test-Path -LiteralPath $CompileDb -PathType Leaf)) {
                throw ("CMake did not produce " + $CompileDb)
            }
        } else {
            throw ("compile_commands.json not found. Generate it with:`n" +
                "  cmake -S `"$Project`" -B `"$Project\build`" -DCMAKE_EXPORT_COMPILE_COMMANDS=ON`n" +
                "or pass -CompileDb <dir or file>, or -GenerateCompileDb, or -Keil.")
        }
    }
    Write-Ok $CompileDb

    Write-Step "Select a sample source for the decryption/parse check"
    if (-not $Sample) { $Sample = Select-Sample -CompileDbPath $CompileDb -Proj $Project }
    if ($Sample) {
        $Sample = [System.IO.Path]::GetFullPath($Sample)
        if (-not (Test-Path -LiteralPath $Sample -PathType Leaf)) {
            throw ("sample not found: " + $Sample)
        }
        Write-Ok $Sample
    } else {
        Write-Warn "no source file found; doctor will parse a built-in snippet (DLP read not tested)"
    }

    if (-not $SkipInstall) {
        Write-Step "Check libclang"
        if (-not (Test-Libclang)) {
            Write-Warn "libclang is not importable; installing"
            $pipArgs = @("-m", "pip", "install", "--no-input", "--disable-pip-version-check", "libclang")
            if ($Wheels) {
                if (-not (Test-Path -LiteralPath $Wheels -PathType Container)) {
                    throw ("wheels directory not found: " + $Wheels)
                }
                $pipArgs += @("--no-index", "--find-links", $Wheels)
            }
            Invoke-Exe -Exe $Python -Argv $pipArgs | Write-Host
            if (-not (Test-Libclang)) { throw "libclang still not importable; check pip output" }
        }
        Write-Ok "libclang importable"

        Write-Step "Check that cppgraph is importable outside the tool directory"
        if (-not (Test-CppgraphImport)) {
            Write-Warn "not installed; doing an editable install into the whitelisted Python"
            $pipArgs = @(
                "-m", "pip", "install", "-e", $ToolRoot,
                "--no-input", "--disable-pip-version-check", "--no-warn-script-location"
            )
            $out = Invoke-Exe -Exe $Python -Argv $pipArgs -AllowFail
            Write-Host $out
            if (-not (Test-CppgraphImport)) {
                Write-Warn "retrying without build isolation"
                $pipArgs += "--no-build-isolation"
                $out = Invoke-Exe -Exe $Python -Argv $pipArgs -AllowFail
                Write-Host $out
            }
            if (-not (Test-CppgraphImport)) {
                throw ("editable install failed. MCP clients will not find cppgraph. " +
                    "Fix pip and rerun, or set PYTHONPATH=" + $ToolRoot + " in the client config.")
            }
        }
        Write-Ok "cppgraph importable"
    } else {
        Write-Warn "-SkipInstall: assuming libclang and cppgraph are already installed"
        if (-not $DryRun) {
            if (-not (Test-Libclang)) { throw "libclang missing; rerun without -SkipInstall" }
            if (-not (Test-CppgraphImport)) {
                Write-Warn "cppgraph is not importable outside the tool directory; MCP clients may fail"
            }
        }
    }

    if (-not $SkipDoctor) {
        Write-Step "Doctor: decryption / libclang / parse / index directory"
        $argv = @("-m", "cppgraph", "doctor", "--project", $Project, "--python", $Python, "--db", $IndexDb)
        if ($Sample) { $argv += @("--sample", $Sample) }
        if ($CompileDb) { $argv += @("--compile-db", $CompileDb) }
        $out = Invoke-Exe -Exe $Python -Argv $argv -AllowFail
        Write-Host $out
        if (-not $DryRun) {
            $problems = @()
            if ($out -notmatch "libclang load: OK") { $problems += "libclang did not load" }
            if ($Sample -and $out -notmatch "NUL bytes: 0") { $problems += "sample read may be ciphertext (NUL bytes)" }
            if ($out -notmatch "parse: OK") { $problems += "sample parse failed" }
            if ($out -match "index dir write: ERROR") { $problems += "cannot write the index directory" }
            if ($problems.Count -gt 0) {
                if ($ForceContinue) {
                    foreach ($p in $problems) { Write-Warn $p }
                } else {
                    throw ("doctor found problems: " + ($problems -join "; ") +
                        ". Fix them, or rerun with -ForceContinue if you know the warnings are benign.")
                }
            } else {
                Write-Ok "doctor checks passed"
            }
        }
    }

    if (-not $SkipIndex) {
        Write-Step "Index the project"
        $argv = @(
            "-m", "cppgraph", "index",
            "--project", $Project, "--db", $IndexDb,
            "--max-file-mb", $maxStr
        )
        if ($CompileDb) { $argv += @("--compile-db", $CompileDb) }
        if ($Jobs -gt 0) { $argv += @("--jobs", [string]$Jobs) }
        if ($Force) { $argv += "--force" }
        foreach ($e in $Exclude) { $argv += @("--exclude", $e) }
        Write-Host "    Indexing; a large first build may take several minutes. Do not close this window..." -ForegroundColor DarkGray
        Invoke-Exe -Exe $Python -Argv $argv -AllowFail -Stream
        if (-not $DryRun) {
            if ($LASTEXITCODE -ne 0) { throw "indexing failed" }
            Write-Ok "index written to $IndexDb"
        }
    }

    if (-not $DryRun -and (Test-Path -LiteralPath $IndexDb -PathType Leaf)) {
        Write-Step "Index status"
        $out = Invoke-Exe -Exe $Python -Argv @(
            "-m", "cppgraph", "status", "--project", $Project, "--db", $IndexDb
        ) -AllowFail
        Write-Host $out
    }

    if (-not $SkipMcpProbe -and -not $DryRun -and (Test-Path -LiteralPath $IndexDb -PathType Leaf)) {
        Write-Step "MCP stdio probe"
        $probe = @(
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{}}}',
            '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
        ) -join "`n"
        $oldEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $out = $probe | & $Python -m cppgraph.mcp_server --db $IndexDb 2>&1 | ForEach-Object {
                if ($_ -is [System.Management.Automation.ErrorRecord]) {
                    $_.Exception.Message
                } else {
                    $_
                }
            } | Out-String
        } finally {
            $ErrorActionPreference = $oldEap
        }
        if ($out -match "cppgraph_path") {
            Write-Ok "tools/list returned cppgraph_path"
        } elseif ($ForceContinue) {
            Write-Warn ("MCP probe failed:`n" + $out)
        } else {
            throw ("MCP probe failed:`n" + $out)
        }
    }

    if ($Clients -ne "none") {
        if ($Clients -ne "print" -and -not $Yes -and -not $DryRun) {
            Write-Host ""
            Write-Host ("About to write MCP client configuration: " + $Clients) -ForegroundColor Yellow
            $answer = Read-Host "Continue? [y/N]"
            if ($answer -notmatch '^(y|yes)$') {
                Write-Warn "client configuration skipped"
                $Clients = "none"
            }
        }
        if ($Clients -ne "none") {
            if ($Clients -eq "print" -and -not $SkipDoctor -and -not $DryRun) {
                Write-Step "Client configuration"
                Write-Host "    (three-client configuration was printed by doctor above)"
            } else {
                Write-Step ("Client configuration: " + $Clients)
                $argv = @(
                    "-m", "cppgraph", "install", "--client", $Clients,
                    "--project", $Project, "--python", $Python, "--db", $IndexDb
                )
                $out = Invoke-Exe -Exe $Python -Argv $argv -AllowFail
                Write-Host $out
                if (-not $DryRun -and $LASTEXITCODE -ne 0) { throw "client configuration failed" }
            }
        }
    }

    if ($Watch) {
        Write-Step "Watch mode (Ctrl+C to stop)"
        $argv = @(
            "-m", "cppgraph", "watch", "--project", $Project, "--db", $IndexDb,
            "--interval", $intervalStr
        )
        if ($CompileDb) { $argv += @("--compile-db", $CompileDb) }
        if ($Jobs -gt 0) { $argv += @("--jobs", [string]$Jobs) }
        foreach ($e in $Exclude) { $argv += @("--exclude", $e) }
        Invoke-Exe -Exe $Python -Argv $argv -Stream
    }

    Write-Host ""
    Write-Host "Setup complete." -ForegroundColor Green
    Write-Host ("  tool:    " + $ToolRoot)
    Write-Host ("  python:  " + $Python)
    Write-Host ("  index:   " + $IndexDb)
    Write-Host ("  mcp:     `"" + $Python + "`" -m cppgraph.mcp_server --db `"" + $IndexDb + "`"")
    Write-Host ""
    Write-Host "Try:"
    Write-Host ("  `"" + $Python + "`" -m cppgraph status --project `"" + $Project + "`"")
    Write-Host ("  `"" + $Python + "`" -m cppgraph path main SomeFunction --project `"" + $Project + "`"")
    Write-Host ("  `"" + $Python + "`" -m cppgraph context `"some area`" --project `"" + $Project + "`"")
    if ($Clients -eq "none") {
        Write-Host "Clients: skipped."
    } elseif ($Clients -eq "print") {
        Write-Host "Clients: configuration printed only; use -Clients all -Yes to write."
    } else {
        Write-Host ("Clients: " + $Clients + " configured; restart the client(s).")
    }
    if ($DryRun) { Write-Host "Dry run: nothing was changed." -ForegroundColor Yellow }
    exit 0
} catch {
    Write-Host ""
    Write-Host ("ERROR: " + $_.Exception.Message) -ForegroundColor Red
    exit 1
} finally {
    Pop-Location
}
