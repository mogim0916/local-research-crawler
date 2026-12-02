<#
.SYNOPSIS
Check local HTTP authentication, MCP tools and a saved body without crawling.
.DESCRIPTION
Reads the existing project .env in a child process; never prints its values.
No server or tunnel is started. No cloud connection is claimed.
#>
[CmdletBinding()]
param([ValidateRange(1, 65535)][int]$Port = 8765)
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectDir '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'The project Python environment is missing. Run windows/setup.ps1 first.'
}
Push-Location -LiteralPath $projectDir
try {
    & $python -X utf8 -W ignore (Join-Path $projectDir 'scripts/check_http_ready.py') --port $Port
    $checkExitCode = $LASTEXITCODE
}
finally { Pop-Location }
exit $checkExitCode
