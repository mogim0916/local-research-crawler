param([int]$Port = 8765)
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectDir
$env:PYTHONUTF8 = '1'
& (Join-Path $projectDir '.venv/Scripts/python.exe') -m local_crawler --transport http --host 127.0.0.1 --port $Port
exit $LASTEXITCODE
