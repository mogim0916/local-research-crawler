#Requires -Version 7
<#
.SYNOPSIS
Register an opt-in Windows Task Scheduler task that checks the news feeds periodically.
.DESCRIPTION
The task runs `local_crawler monitor-news` from this project's virtual environment as the
current user, only while that user is logged on, with the same robots, pacing and archive
rules as the other tools. New items are remembered in the project database (read them later
with the monitor_news tool and since_hours); the last run's JSON result is also written to
data/news-monitor-last-run.json. Nothing is registered unless you run this script, and it
never changes or removes other tasks. A task with the same name is not replaced unless -Force.
.EXAMPLE
./windows/register-news-monitor.ps1 -At 07:30
./windows/register-news-monitor.ps1 -At 06:00 -RepeatEveryHours 6 -Outlets knowable,nasa,hani_science
.NOTES
Remove with: Unregister-ScheduledTask -TaskName LocalResearchCrawler-NewsMonitor -Confirm:$false
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^([01]\d|2[0-3]):[0-5]\d$')][string]$At,
    [ValidateRange(0, 24)][int]$RepeatEveryHours = 0,
    [ValidatePattern('^[a-z0-9][a-z0-9_-]*$')][string[]]$Outlets = @(),
    [ValidateRange(1, 50)][int]$LimitPerOutlet = 10,
    [switch]$NoBodies,
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$TaskName = 'LocalResearchCrawler-NewsMonitor',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $projectDir '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) { throw 'Run windows/setup.ps1 first.' }
$outputPath = Join-Path $projectDir 'data/news-monitor-last-run.json'

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing -and -not $Force) {
    throw "A scheduled task named $TaskName already exists. Use -Force to replace it, or choose another -TaskName."
}

# Arguments are quoted paths plus validated ids and numbers only; the task runs python directly.
$arguments = @('-m', 'local_crawler', '--project-dir', "`"$projectDir`"", 'monitor-news',
               '--limit-per-outlet', $LimitPerOutlet, '--output', "`"$outputPath`"")
if ($Outlets.Count -gt 0) { $arguments += @('--outlets') + $Outlets }
if ($NoBodies) { $arguments += '--no-bodies' }
$action = New-ScheduledTaskAction -Execute $venvPython -Argument ($arguments -join ' ') -WorkingDirectory $projectDir

$startTime = [datetime]::ParseExact($At, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture)
if ($RepeatEveryHours -gt 0) {
    $trigger = New-ScheduledTaskTrigger -Once -At $startTime -RepetitionInterval (New-TimeSpan -Hours $RepeatEveryHours) -RepetitionDuration (New-TimeSpan -Days 3650)
} else {
    $trigger = New-ScheduledTaskTrigger -Daily -At $startTime
}
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $outputPath) | Out-Null
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description 'Checks chosen science/academic news feeds with local-research-crawler (opt-in).' -Force:$Force | Out-Null

$schedule = if ($RepeatEveryHours -gt 0) { "from $At, every $RepeatEveryHours h" } else { "daily at $At" }
Write-Host "Registered scheduled task '$TaskName' ($schedule)."
Write-Host "Command: $venvPython $($arguments -join ' ')"
Write-Host "Last result: $outputPath"
Write-Host "Test now:   Start-ScheduledTask -TaskName $TaskName"
Write-Host "Remove:     Unregister-ScheduledTask -TaskName $TaskName -Confirm:`$false"
