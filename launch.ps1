$ErrorActionPreference = 'Stop'
$chalkPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $chalkPython)) { throw 'Run install.ps1 first.' }
Push-Location -LiteralPath $PSScriptRoot
try {
    & $chalkPython -m chalk @args
    $chalkExit = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $chalkExit
