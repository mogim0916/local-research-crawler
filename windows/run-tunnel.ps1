<#
.SYNOPSIS
Validate or run an explicitly configured private MCP tunnel to this crawler.
.DESCRIPTION
Check performs local validation only. Doctor contacts the configured tunnel
service and local MCP server. Run starts the foreground tunnel client; Ctrl+C
stops it. Neither mode creates a tunnel, organization, key, or plugin.
The official tunnel-client executable must already be installed and verified.
#>
[CmdletBinding()]
param(
    [ValidateSet('Check', 'Doctor', 'Run')][string]$Action = 'Check',
    [string]$TunnelClient = '',
    [string]$TunnelEnvFile = '',
    [string]$CrawlerEnvFile = ''
)

$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
if (-not $TunnelEnvFile) { $TunnelEnvFile = Join-Path $projectDir '.tools/tunnel/tunnel.env' }
if (-not $CrawlerEnvFile) { $CrawlerEnvFile = Join-Path $projectDir '.env' }

function Read-LiteralEnvFile {
    param([string]$Path, [string[]]$AllowedKeys, [switch]$RejectUnknown)
    $values = @{}
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $values }
    if ((Get-Item -LiteralPath $Path).Length -gt 65536) { throw 'Environment file exceeds 64 KiB.' }
    $lineNumber = 0
    foreach ($line in [IO.File]::ReadAllLines((Get-Item -LiteralPath $Path).FullName)) {
        $lineNumber++
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
        if ($trimmed -notmatch '^([A-Z][A-Z0-9_]*)=(.*)$') {
            throw "Invalid environment-file syntax on line $lineNumber; expected literal KEY=VALUE."
        }
        $key = $Matches[1]
        $value = $Matches[2].Trim()
        if ($AllowedKeys -notcontains $key) {
            if ($RejectUnknown) { throw "Unsupported environment variable on line $lineNumber." }
            continue
        }
        if ($values.ContainsKey($key)) { throw "Duplicate environment variable on line $lineNumber." }
        if ($value.StartsWith('"') -or $value.StartsWith("'")) {
            if ($value.Length -lt 2 -or $value[$value.Length - 1] -ne $value[0]) {
                throw "Unclosed literal quote on environment-file line $lineNumber."
            }
            $value = $value.Substring(1, $value.Length - 2)
        }
        # No expression evaluation, interpolation, escape expansion, or sourcing.
        $values[$key] = $value
    }
    return $values
}

function Get-ConfiguredValue {
    param([string]$Name, [hashtable]$FileValues, [string]$Default = '')
    $current = [Environment]::GetEnvironmentVariable($Name, 'Process')
    if (-not [string]::IsNullOrEmpty($current)) { return $current }
    if ($FileValues.ContainsKey($Name)) { return [string]$FileValues[$Name] }
    return $Default
}

$tunnelValues = Read-LiteralEnvFile $TunnelEnvFile @(
    'CONTROL_PLANE_TUNNEL_ID', 'CONTROL_PLANE_API_KEY', 'MCP_SERVER_URL'
) -RejectUnknown
$crawlerValues = Read-LiteralEnvFile $CrawlerEnvFile @('MCP_BEARER_TOKEN')
$tunnelId = Get-ConfiguredValue 'CONTROL_PLANE_TUNNEL_ID' $tunnelValues
$runtimeKey = Get-ConfiguredValue 'CONTROL_PLANE_API_KEY' $tunnelValues
$crawlerToken = Get-ConfiguredValue 'MCP_BEARER_TOKEN' $crawlerValues
$upstream = Get-ConfiguredValue 'MCP_SERVER_URL' $tunnelValues 'http://127.0.0.1:8765/mcp/'

if ($tunnelId -cnotmatch '^tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}$') {
    throw 'A registered CONTROL_PLANE_TUNNEL_ID is required. Preserve the complete service-returned ID.'
}
if ($runtimeKey.Length -lt 20 -or $runtimeKey.Length -gt 4096 -or
        $runtimeKey -cnotmatch '^[A-Za-z0-9._~+/-]+=*$' -or $runtimeKey -match '^(change-me|replace|your)') {
    throw 'CONTROL_PLANE_API_KEY must contain the tunnel runtime key; no fallback account key is used.'
}
if ($crawlerToken.Length -lt 32 -or $crawlerToken.Length -gt 4096 -or
        $crawlerToken -cnotmatch '^[A-Za-z0-9._~+/-]+=*$' -or $crawlerToken -match '^change-me') {
    throw 'A valid MCP_BEARER_TOKEN of at least 32 characters is required from the crawler environment.'
}
if ($upstream -cnotmatch '^http://(?:127\.0\.0\.1|\[::1\]):[0-9]{1,5}/mcp/$') {
    throw 'MCP_SERVER_URL must be a literal loopback HTTP address with an explicit port and /mcp/ path.'
}
$upstreamUri = $null
if (-not [Uri]::TryCreate($upstream, [UriKind]::Absolute, [ref]$upstreamUri) -or
        $upstreamUri.Port -lt 1 -or $upstreamUri.Port -gt 65535 -or
        $upstreamUri.UserInfo -or $upstreamUri.Query -or $upstreamUri.Fragment) {
    throw 'MCP_SERVER_URL has an invalid loopback endpoint.'
}

if (-not $TunnelClient) {
    $staged = Join-Path $projectDir '.tools/tunnel-client-v0.0.21/bin/tunnel-client.exe'
    if (Test-Path -LiteralPath $staged -PathType Leaf) { $TunnelClient = $staged }
    else { $TunnelClient = 'tunnel-client.exe' }
}
$clientCommand = Get-Command $TunnelClient -CommandType Application, ExternalScript -ErrorAction SilentlyContinue
if (-not $clientCommand) { throw 'Verified tunnel-client executable not found. Supply -TunnelClient with its path.' }
$clientPath = $clientCommand.Source
if ($Action -eq 'Check') {
    [pscustomobject]@{
        status = 'local_configuration_valid'
        action = 'Check'
        upstream = $upstream
        credentials_present = $true
        network_attempted = $false
        cloud_connected = $false
    }
    return
}

# Snapshot only variables relevant to this subprocess. Other account secrets
# are neither inspected nor copied to configuration files. Remove inherited
# tunnel settings that could add targets, change origins, or enable raw logs.
$managedNames = @(
    'CONTROL_PLANE_API_KEY', 'CONTROL_PLANE_TUNNEL_ID', 'MCP_SERVER_URL',
    'MCP_OAUTH_DISCOVERY', 'MCP_EXTRA_HEADERS', 'CRAWLER_UPSTREAM_AUTHORIZATION',
    'OPENAI_API_KEY', 'OPENAI_ADMIN_KEY', 'NO_PROXY', 'ALLOW_REMOTE_UI', 'OPEN_WEB_UI', 'PID_FILE'
)
foreach ($entry in Get-ChildItem Env:) {
    if ($entry.Name -match '^(CONTROL_PLANE_|MCP_|TUNNEL_CLIENT_|HEALTH_|ADMIN_UI_|LOG_|HARPOON_|CLOUDFLARED_)') {
        $managedNames += $entry.Name
    }
}
$managedNames = @($managedNames | Select-Object -Unique)
$previous = @{}
foreach ($name in $managedNames) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$upstreamAuthorization = 'Bearer ' + $crawlerToken
$failure = $null
try {
    foreach ($name in $managedNames) { [Environment]::SetEnvironmentVariable($name, $null, 'Process') }
    [Environment]::SetEnvironmentVariable('CONTROL_PLANE_API_KEY', $runtimeKey, 'Process')
    [Environment]::SetEnvironmentVariable('CONTROL_PLANE_TUNNEL_ID', $tunnelId, 'Process')
    [Environment]::SetEnvironmentVariable('CRAWLER_UPSTREAM_AUTHORIZATION', $upstreamAuthorization, 'Process')
    $noProxy = @('127.0.0.1', 'localhost', '::1')
    if ($previous['NO_PROXY']) { $noProxy += $previous['NO_PROXY'].Split(',') }
    [Environment]::SetEnvironmentVariable('NO_PROXY', (($noProxy | Select-Object -Unique) -join ','), 'Process')
    $arguments = @(
        $Action.ToLowerInvariant(),
        '--control-plane.base-url=https://api.openai.com',
        '--control-plane.api-key=env:CONTROL_PLANE_API_KEY',
        ('--control-plane.tunnel-id=' + $tunnelId),
        ('--mcp.server-url=' + $upstream),
        '--mcp.extra-headers=Authorization: env:CRAWLER_UPSTREAM_AUTHORIZATION',
        '--mcp.oauth-discovery=disabled',
        '--mcp.startup-wait-timeout=10s', '--mcp.max-concurrent-requests=4',
        '--health.listen-addr=127.0.0.1:0',
        '--allow-remote-ui=false', '--open-web-ui=false',
        '--log.level=info', '--log.format=json', '--log.http-raw-unsafe=false'
    )
    if ($Action -eq 'Doctor') { $arguments += '--explain' }
    $global:LASTEXITCODE = 0
    & $clientPath @arguments 2>&1 | ForEach-Object {
        # Defense in depth for an unexpected client error. Raw HTTP logging is
        # disabled above; literal credentials never enter argv or this script's messages.
        $safeLine = $_.ToString().Replace($upstreamAuthorization, '[REDACTED]')
        $safeLine = $safeLine.Replace($runtimeKey, '[REDACTED]').Replace($crawlerToken, '[REDACTED]')
        Write-Output $safeLine
    }
    if ($LASTEXITCODE -ne 0) { $failure = 'tunnel-client exited unsuccessfully; review the redacted output.' }
}
catch {
    $failure = 'tunnel-client could not complete; credentials were not included in this error.'
}
finally {
    foreach ($name in $managedNames) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
    $runtimeKey = $null
    $crawlerToken = $null
    $upstreamAuthorization = $null
    $tunnelValues.Clear()
    $crawlerValues.Clear()
}
if ($failure) { throw $failure }
