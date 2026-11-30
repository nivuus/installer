<#
    A fake Windows guest for console/guest/update-agent.ps1, dot-sourced by
    test_update_agent.ps1 before the real script runs.

    PowerShell resolves a FUNCTION before a cmdlet of the same name, and a
    script started with & sees the caller's functions. So the script under
    test is the real file, unmodified; only the few Windows-only commands it
    calls are replaced here: the Task Scheduler, the process table and the
    TCP table. Everything else is real: the files, Get-FileHash,
    [IO.File]::Replace, the named mutex, and the platform endpoint, which the
    test opens as a real listening socket.

    The fake Task Scheduler behaves like the guest's: Start-ScheduledTask runs
    "run-agent.ps1", i.e. writes agent-session.txt and starts whatever
    agent.exe currently says it is. The fake binaries are text files whose
    first word is the behaviour:

      good       a supervisor + one child; the supervisor connects
      noconnect  a supervisor that never reaches the platform
      crash      exits at once
      flaky      connects, then dies at its second look at the process table, i.e. within the stability window

    A run-agent.ps1 containing BROKEN-LAUNCHER starts nothing at all.

    $Fake.StartThrows makes the next N starts throw, as a Task Scheduler
    refusing them would.

    Stop-ScheduledTask ends the task but, like the real one, leaves the
    agent.exe processes running: the script must kill them itself.
#>

$global:Fake = @{
    Exe = $null; StateDir = $null; Port = 0
    TaskRegistered = $true; TaskState = 'Running'
    Procs = New-Object System.Collections.ArrayList
    Conns = New-Object System.Collections.ArrayList
    NextPid = 1000; Looks = 0
    Events = New-Object System.Collections.ArrayList
    Unkillable = @()
    Session = 1; LoggedOn = $true; StartThrows = 0
}

function global:Fake-Launch {
    $kind = ((Get-Content -Path $Fake.Exe -Raw) -split '\s+')[0]
    [void]$Fake.Events.Add("launch $kind")
    # A launcher that cannot start the agent (run-agent.ps1 throwing before it
    # writes the session file): nothing runs, as with a real one.
    $launcher = Join-Path (Split-Path -Parent $Fake.Exe) 'run-agent.ps1'
    if ((Test-Path $launcher) -and ((Get-Content -Path $launcher -Raw) -match 'BROKEN-LAUNCHER')) {
        $Fake.TaskState = 'Ready'; return
    }
    New-Item -ItemType Directory -Force -Path $Fake.StateDir | Out-Null
    Set-Content -Path (Join-Path $Fake.StateDir 'agent-session.txt') -Value '1' -NoNewline
    if ($kind -eq 'crash') { $Fake.TaskState = 'Ready'; return }
    $sup = $Fake.NextPid; $Fake.NextPid += 10
    $dieAt = -1
    if ($kind -eq 'flaky') { $dieAt = $Fake.Looks + 2 }
    [void]$Fake.Procs.Add([pscustomobject]@{
        ProcessId = $sup; ParentProcessId = 7; SessionId = $Fake.Session
        ExecutablePath = $Fake.Exe; Name = 'agent.exe'; DieAt = $dieAt })
    [void]$Fake.Procs.Add([pscustomobject]@{
        ProcessId = $sup + 1; ParentProcessId = $sup; SessionId = $Fake.Session
        ExecutablePath = $Fake.Exe; Name = 'agent.exe'; DieAt = -1 })
    if ($kind -ne 'noconnect') {
        [void]$Fake.Conns.Add([pscustomobject]@{
            OwningProcess = $sup; RemoteAddress = '127.0.0.1'
            RemotePort = $Fake.Port; State = 'Established' })
    }
}

# A guest as provisioning leaves it: the task runs a healthy agent.
function global:Fake-Boot { Fake-Launch; $Fake.TaskState = 'Running' }

function global:Fake-Remove([int]$Id) {
    foreach ($p in @($Fake.Procs | Where-Object { $_.ProcessId -eq $Id })) { $Fake.Procs.Remove($p) }
    foreach ($c in @($Fake.Conns | Where-Object { $_.OwningProcess -eq $Id })) { $Fake.Conns.Remove($c) }
}

function global:Get-ScheduledTask {
    [CmdletBinding()] param([string]$TaskName)
    if (-not $Fake.TaskRegistered) { return $null }
    [pscustomobject]@{ TaskName = $TaskName; State = $Fake.TaskState }
}

function global:Stop-ScheduledTask {
    [CmdletBinding()] param([string]$TaskName)
    [void]$Fake.Events.Add('stop-task')
    $Fake.TaskState = 'Ready'
}

function global:Start-ScheduledTask {
    [CmdletBinding()] param([string]$TaskName)
    if ($Fake.StartThrows -gt 0) {
        $Fake.StartThrows -= 1
        throw 'The task scheduler refused the start (fake)'
    }
    [void]$Fake.Events.Add('start-task')
    $Fake.TaskState = 'Running'
    Fake-Launch
}

function global:Get-CimInstance {
    [CmdletBinding()] param([string]$ClassName, [string]$Filter)
    $Fake.Looks += 1
    foreach ($p in @($Fake.Procs | Where-Object { $_.DieAt -ge 0 -and $Fake.Looks -ge $_.DieAt })) {
        Fake-Remove $p.ProcessId
    }
    $name = [regex]::Match($Filter, "Name = '([^']+)'").Groups[1].Value
    if ($name -eq 'explorer.exe') {
        if ($Fake.LoggedOn) {
            return @([pscustomobject]@{ ProcessId = 5; ParentProcessId = 4; SessionId = $Fake.Session
                                        ExecutablePath = 'C:\Windows\explorer.exe'; Name = 'explorer.exe' })
        }
        return @()
    }
    @($Fake.Procs | Where-Object { $_.Name -eq $name })
}

function global:Stop-Process {
    [CmdletBinding()] param([int]$Id, [switch]$Force)
    if ($Fake.Unkillable -contains $Id) { return }
    [void]$Fake.Events.Add("kill $Id")
    Fake-Remove $Id
}

function global:Get-NetTCPConnection {
    [CmdletBinding()] param([string[]]$State)
    @($Fake.Conns)
}
