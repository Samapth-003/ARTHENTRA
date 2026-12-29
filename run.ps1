# One command: installs into .venv the first time, then starts the dashboard and API.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$python = ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) { py -3 -m venv .venv } else { python -m venv .venv }
    if ($LASTEXITCODE -ne 0) { throw "Python 3.11 or newer is needed: https://www.python.org/downloads/" }
}
& $python -c "import sys; sys.exit(sys.version_info < (3, 11))"
if ($LASTEXITCODE -ne 0) {
    throw "This needs Python 3.11 or newer. Install it from https://www.python.org/downloads/, delete the .venv folder and run this again."
}
if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env" }
# The mark holds the list that was installed, so a new version with new packages installs them.
$mark = ".venv\.installed"
$wanted = (Get-FileHash "requirements.lock").Hash
if (-not (Test-Path $mark) -or (Get-Content $mark -TotalCount 1) -ne $wanted) {
    Write-Host "Installing the packages. The first time takes a few minutes ..."
    & $python -m pip install --quiet -r requirements.lock
    if ($LASTEXITCODE -ne 0) { throw "Installing the packages failed." }
    & $python -m pip install --quiet --no-deps -e .
    if ($LASTEXITCODE -ne 0) { throw "Installing ARTHANETRA failed." }
    Set-Content $mark $wanted
}
# The type matters: PowerShell would otherwise split the single word "serve" into letters.
[string[]]$command = if ($args.Count) { $args } else { "serve" }
& $python -m arthanetra @command
exit $LASTEXITCODE
