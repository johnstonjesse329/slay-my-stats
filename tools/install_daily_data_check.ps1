<#
.SYNOPSIS
  Registers the daily Task Scheduler task "SlayMyStats daily data check" (tools/daily_data_check.py).

.DESCRIPTION
  Daily at 05:15 local time, hidden (pythonw from the repo folder's venv), script and working directory in the
  daily tests worktree (the check itself moves it to the commit live on prod), "run as soon as possible after a scheduled
  start is missed", one instance at a time, 2 hour limit, low priority. Runs as the current user, only while
  logged on and with a network. Creates no worktree. Paths must be absolute. Install only once the check
  passes by hand.

    .\tools\install_daily_data_check.ps1 -DryRun     # print and validate the task XML, register nothing
    .\tools\install_daily_data_check.ps1             # register (or replace) the task
    .\tools\install_daily_data_check.ps1 -Remove     # unregister it
#>
param(
    [switch]$DryRun,
    [switch]$Remove,
    [string]$RepoFolder = 'E:\GitHub repos\slay-my-stats',
    [string]$Worktree = 'E:\GitHub repos\smst-daily-tests',
    [string]$TaskName = 'SlayMyStats daily data check'
)
$ErrorActionPreference = 'Stop'

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed '$TaskName'."
    return
}

$pythonw = Join-Path $RepoFolder 'infra\.venv\Scripts\pythonw.exe'
$script = Join-Path $Worktree 'tools\daily_data_check.py'
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$start = (Get-Date).Date.AddHours(5).AddMinutes(15).ToString('yyyy-MM-ddTHH:mm:ss')
$esc = { param($s) [System.Security.SecurityElement]::Escape($s) }

$arguments = "`"$script`""
$xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>The published data against the raw uploads once a day; silent unless something fails. Output: local_data\daily_data_check in the repo folder</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>$start</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>$(& $esc $user)</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <AllowHardTerminate>true</AllowHardTerminate>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Priority>8</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$(& $esc $pythonw)</Command>
      <Arguments>$(& $esc $arguments)</Arguments>
      <WorkingDirectory>$(& $esc $Worktree)</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

$doc = [xml]$xml
$ns = New-Object System.Xml.XmlNamespaceManager($doc.NameTable)
$ns.AddNamespace('t', 'http://schemas.microsoft.com/windows/2004/02/mit/task')
$checks = [ordered]@{
    'daily at 05:15'              = ($doc.SelectSingleNode('//t:DaysInterval', $ns).InnerText -eq '1') -and $start.EndsWith('T05:15:00')
    'run after a missed start'    = $doc.SelectSingleNode('//t:StartWhenAvailable', $ns).InnerText -eq 'true'
    '2 hour time limit'           = $doc.SelectSingleNode('//t:ExecutionTimeLimit', $ns).InnerText -eq 'PT2H'
    'hidden'                      = $doc.SelectSingleNode('//t:Hidden', $ns).InnerText -eq 'true'
    'working dir is the worktree' = $doc.SelectSingleNode('//t:WorkingDirectory', $ns).InnerText -eq $Worktree
    'one instance at a time'      = $doc.SelectSingleNode('//t:MultipleInstancesPolicy', $ns).InnerText -eq 'IgnoreNew'
    'pythonw exists'              = Test-Path -LiteralPath $pythonw
    'daily worktree exists'       = Test-Path -LiteralPath $script
    'needs a network'             = $doc.SelectSingleNode('//t:RunOnlyIfNetworkAvailable', $ns).InnerText -eq 'true'
    'paths are absolute'          = @($RepoFolder, $Worktree | Where-Object { $_ -notmatch '^([A-Za-z]:\\|\\\\)' }).Count -eq 0
}
$bad = @($checks.GetEnumerator() | Where-Object { -not $_.Value })
foreach ($c in $checks.GetEnumerator()) { Write-Output ("{0,-28} {1}" -f $c.Key, $(if ($c.Value) { 'ok' } else { 'MISSING' })) }
if (-not $checks['daily worktree exists']) {
    Write-Output "Make the worktree first:  git -C `"$RepoFolder`" fetch origin main; git -C `"$RepoFolder`" worktree add --detach `"$Worktree`" origin/main"
}

if ($DryRun) {
    Write-Output $xml
    if ($bad.Count) { Write-Output "dry run: $($bad.Count) problem(s)" }
    return
}
if ($bad.Count) { throw "Not registering: $($bad.Count) check(s) failed." }
Register-ScheduledTask -TaskName $TaskName -Xml $xml -Force | Out-Null
Write-Output "Registered '$TaskName': daily at 05:15."
