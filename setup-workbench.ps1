$ErrorActionPreference = "Stop"
$setup = Join-Path $PSScriptRoot "tools/setup_workbench.py"

$python = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
if (Test-Path ".venv\Scripts\python.exe") {
    $python = ".venv\Scripts\python.exe"
} elseif (!(Test-Path $python)) {
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        & py -3.12 -c "import sys" 2>$null
        if ($LASTEXITCODE -eq 0) {
            & py -3.12 $setup @args
            exit $LASTEXITCODE
        }
    }
    $language = @($env:LC_ALL, $env:LC_MESSAGES, $env:LANG, (Get-UICulture).Name) | Where-Object { $_ } | Select-Object -First 1
    for ($i = 0; $i -lt $args.Count; $i++) {
        if ($args[$i] -eq "--lang") { $language = $args[$i + 1] }
        if ($args[$i] -match "^--lang=(.+)$") { $language = $Matches[1] }
    }
    if (!(Get-Command winget -ErrorAction SilentlyContinue)) {
        if ($language -match '^zh([_.-]|$)') { throw "请安装 CPython 3.12，并确保 Windows Python 启动器可以找到它。" }
        throw "Install CPython 3.12 and make it available via the Windows Python launcher first."
    }
    & winget install --id Python.Python.3.12 --exact --scope user --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if (!(Test-Path $python)) {
        if ($language -match '^zh([_.-]|$)') { throw "请打开新的 PowerShell 窗口并重新运行此脚本。" }
        throw "Open a new PowerShell window and run this script again."
    }
}

& $python $setup @args
exit $LASTEXITCODE
