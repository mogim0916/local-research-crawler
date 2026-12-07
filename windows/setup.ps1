param([string]$Python = '', [switch]$Browser, [switch]$AppShortcuts)
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectDir
$env:PYTHONUTF8 = '1'
$venvPython = Join-Path $projectDir '.venv/Scripts/python.exe'

if (-not (Test-Path -LiteralPath $venvPython)) {
    if (-not $Python) {
        $codexPython = Join-Path $env:USERPROFILE '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
        if (Test-Path -LiteralPath $codexPython) { $Python = $codexPython }
        else {
            $candidate = Get-Command python -ErrorAction SilentlyContinue
            if ($candidate -and $candidate.Source -notlike '*WindowsApps*') { $Python = $candidate.Source }
        }
    }
    if (-not $Python) { throw 'Python 3.11-3.13 is required. Run setup.ps1 -Python C:/path/to/python.exe.' }
    & $Python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment.' }
}
& $venvPython -m pip install -r requirements-windows.lock --disable-pip-version-check
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
& $venvPython -m pip install --no-deps -e . --disable-pip-version-check
if ($LASTEXITCODE -ne 0) { throw 'Project installation failed.' }
if ($Browser) {
    # Optional JavaScript rendering. Installing does not enable it: set CRAWLER_BROWSER=on in .env.
    & $venvPython -m pip install -e '.[browser]' --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw 'Playwright installation failed.' }
    & $venvPython -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw 'Chromium download failed.' }
}
if (-not (Test-Path -LiteralPath '.env')) {
    $token = & $venvPython -c 'import secrets; print(secrets.token_urlsafe(32))'
    $template = [IO.File]::ReadAllText((Join-Path $projectDir '.env.example'))
    [IO.File]::WriteAllText((Join-Path $projectDir '.env'), $template.Replace('MCP_BEARER_TOKEN=', "MCP_BEARER_TOKEN=$token"), [Text.UTF8Encoding]::new($false))
}
New-Item -ItemType Directory -Force -Path 'inbox', 'data' | Out-Null
& $venvPython -m local_crawler doctor
if ($LASTEXITCODE -ne 0) { throw 'Configuration check failed.' }
if ($AppShortcuts) {
    & $venvPython -m local_crawler.desktop install-shortcuts --project-dir $projectDir
    if ($LASTEXITCODE -ne 0) { throw 'App shortcut installation failed.' }
}
