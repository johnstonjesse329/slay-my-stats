<#
.SYNOPSIS
  Registers the hourly Task Scheduler task "SlayMyStats build watch" (tools/build_watch.py, local checks only; no AWS calls).

.DESCRIPTION
  Hourly, hidden (pythonw, no console window), working directory = the repo folder (so the job runs the
  merged code there), "run as soon as possible after a scheduled start is missed", one instance at a
  time. A run that takes the data-only snapshot itself (tools/auto_snapshot.py: refresh up to 40 min) may
  last hours, so the execution limit is 4 hours; hourly starts that arrive meanwhile are ignored. Runs as the current user, only while logged on. Its output goes to
  local_data\build_watch\alerts.log and state.json in the repo folder.

    .\tools\install_build_watch.ps1 -DryRun     # print and validate the task XML, register nothing
    .\tools\install_build_watch.ps1             # register (or replace) the task
    .\tools\install_build_watch.ps1 -Remove     # unregister it
#>
param(
    [switch]$DryRun,
    [switch]$Remove,
    [string]$RepoFolder = 'E:\GitHub repos\slay-my-stats',
    [string]$TaskName = 'SlayMyStats build watch'
)
$ErrorActionPreference = 'Stop'

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed '$TaskName'."
    return
}

$pythonw = Join-Path $RepoFolder 'infra\.venv\Scripts\pythonw.exe'
$script = Join-Path $RepoFolder 'tools\build_watch.py'
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$start = (Get-Date).Date.AddHours((Get-Date).Hour + 1).ToString('yyyy-MM-ddTHH:mm:ss')
$esc = { param($s) [System.Security.SecurityElement]::Escape($s) }

$xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Hourly check for a new Slay the Spire 2 build (archive, mod compile check, data-only snapshot; local only, no AWS). Output: local_data\build_watch\alerts.log</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>PT1H</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>$start</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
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
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT4H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$(& $esc $pythonw)</Command>
      <Arguments>"$(& $esc $script)"</Arguments>
      <WorkingDirectory>$(& $esc $RepoFolder)</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

# Validate: well-formed, the pieces the brief asks for are present, and what it runs exists.
$doc = [xml]$xml
$ns = New-Object System.Xml.XmlNamespaceManager($doc.NameTable)
$ns.AddNamespace('t', 'http://schemas.microsoft.com/windows/2004/02/mit/task')
$checks = [ordered]@{
    'hourly repetition'           = $doc.SelectSingleNode('//t:Repetition/t:Interval', $ns).InnerText -eq 'PT1H'
    'run after a missed start'    = $doc.SelectSingleNode('//t:StartWhenAvailable', $ns).InnerText -eq 'true'
    'multi-hour time limit'       = $doc.SelectSingleNode('//t:ExecutionTimeLimit', $ns).InnerText -eq 'PT4H'
    'hidden'                      = $doc.SelectSingleNode('//t:Hidden', $ns).InnerText -eq 'true'
    'working dir is the repo'     = $doc.SelectSingleNode('//t:WorkingDirectory', $ns).InnerText -eq $RepoFolder
    'one instance at a time'      = $doc.SelectSingleNode('//t:MultipleInstancesPolicy', $ns).InnerText -eq 'IgnoreNew'
    'pythonw exists'              = Test-Path -LiteralPath $pythonw
    'build_watch.py exists'       = Test-Path -LiteralPath $script
}
$bad = @($checks.GetEnumerator() | Where-Object { -not $_.Value })
foreach ($c in $checks.GetEnumerator()) { Write-Output ("{0,-28} {1}" -f $c.Key, $(if ($c.Value) { 'ok' } else { 'MISSING' })) }

if ($DryRun) {
    Write-Output $xml
    if ($bad.Count) { Write-Output "dry run: $($bad.Count) problem(s) (expected until this is merged into the repo folder)" }
    return
}
if ($bad.Count) { throw "Not registering: $($bad.Count) check(s) failed." }
Register-ScheduledTask -TaskName $TaskName -Xml $xml -Force | Out-Null
Write-Output "Registered '$TaskName': hourly, first run at $start."
