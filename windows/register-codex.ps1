$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $projectDir '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) { throw 'Run windows/setup.ps1 first.' }
& codex mcp add local-research-crawler --env PYTHONUTF8=1 -- $venvPython -m local_crawler --project-dir $projectDir --transport stdio
if ($LASTEXITCODE -ne 0) { throw 'Codex MCP registration failed.' }
& codex mcp get local-research-crawler
