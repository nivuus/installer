<#
    Replace the desk agent of an ALREADY PROVISIONED guest, as one guest-side
    transaction. Run by console/guest/agent_sync.py on the host, through
    WinRM, from the Console share where the host staged this script and the
    binary:

        powershell -NoProfile -ExecutionPolicy Bypass -File <share>\update-agent.ps1 `
            -Source <share>\agent-<sha256>.exe -Sha256 <sha256> -DeskVersion <v>
        ... -Sha256 <rejected sha256> -DeskVersion <v> -Rollback

    provision/40-agent.ps1 lays the agent down ONCE, at provisioning. This
    script is what makes a later desk release reach the same guest. It
    touches agent.exe and nothing else: run-agent.ps1 (which carries the
    platform enrolment, AGENT_VM / AGENT_SECRET) and the scheduled task are
    left exactly as they are, and the agent is restarted through that task,
    so it comes back in session 1 the way every logon starts it.

    Why ONE transaction in the guest rather than a sequence of WinRM calls
    driven from the host: the window without an agent must not depend on the
    host staying alive. Everything slow (copy, hash) happens while the old
    agent still runs; the window is stop -> rename -> start.

    The order, and what each step protects:

      1. a named mutex: two passes never interleave (a host timer tick and a
         manual run, or a pass whose host client died and a new one).
      2. nothing provisioned yet (no agent.exe or no task) -> DEFERRED.
         Provisioning installs the agent itself. Nobody logged on yet (a
         cold boot answers WinRM before autologon) -> DEFERRED.
      3. the platform endpoint, read from the LIVE run-agent.ps1. No endpoint,
         no health check, so no swap -> REFUSED.
      4. already the published binary and running -> done.
      5. the platform does not accept connections -> DEFERRED. A health check
         against a platform that is down would reject a good binary. Then,
         already the published binary but not running (a previous pass
         interrupted between stop and start) -> start it, and stop there.
      6. copy to agent.exe.new on C: and hash THAT copy. The share is
         writable by the guest, so its file proves nothing.
      7. stop the task, then every agent.exe at this path (the supervisor
         first: it respawns its children), and wait for none to be left.
      8. [IO.File]::Replace: agent.exe.new becomes agent.exe and the old
         binary becomes agent.exe.previous (exactly one rollback copy).
      9. start the task, then the health probe (below).
     10. unhealthy -> roll back: the new binary is kept as agent.exe.rejected
         for diagnosis, agent.exe.previous goes back in place, the task is
         started again and probed again.
     Anything that throws after the stop (a locked file, a start the Task
     Scheduler refuses) is caught: the previous binary goes back if the swap
     happened, and the task is started in every case.

    -Rollback (agent_sync.py --reject): the operator found the new agent
    broken in a way the probe cannot see. agent.exe must still be the
    rejected -Sha256; agent.exe.previous goes back in place as in step 10.

    THE HEALTH PROBE, the same one before and after a swap: run-agent.ps1
    wrote agent-session.txt for this start (it writes it just before it
    invokes the agent; it is removed before every start), a supervisor (an agent.exe at this path whose parent
    is not an agent.exe) runs in the logged-on session, it holds an ESTABLISHED TCP
    connection to the platform endpoint, and the same PID still does after
    the stability window. It proves the agent started, reached the platform
    and stayed. It does NOT prove capture, audio, microphone or gamepad: no
    signal for those exists without a client session.

    Exit codes (the host maps them, see agent_sync.py):
      0 updated   10 already current   20 deferred   30 refused
      40 rolled back (the previous agent runs again)
      50 rollback failed: the previous binary is back in place but does not
         pass the probe either
    The last line of output is always "RESULT <word> <detail>".

    Windows PowerShell 5.1 syntax only: no ternary, no ?? / ?., no ::new().
#>
param(
    [Parameter(Mandatory = $true)][string]$Sha256,
    [Parameter(Mandatory = $true)][string]$DeskVersion,
    [string]$Source,
    [switch]$Rollback,
    [string]$AgentDir = 'C:\nivuus\agent',
    [string]$StateDir = 'C:\nivuus\state',
    [string]$TaskName = 'guacamole-agent',
    [int]$StopTimeoutS = 30,
    [int]$StartTimeoutS = 90,
    [int]$StableS = 60,
    [int]$PollMs = 1000
)

$ErrorActionPreference = 'Stop'

$Exe = Join-Path $AgentDir 'agent.exe'
$New = "$Exe.new"
$Previous = "$Exe.previous"
$Rejected = "$Exe.rejected"
$Launcher = Join-Path $AgentDir 'run-agent.ps1'
$SessionFile = Join-Path $StateDir 'agent-session.txt'

function Finish([int]$Code, [string]$Word, [string]$Detail) {
    Write-Output "RESULT $Word $Detail"
    exit $Code
}

function Step([string]$Message) { Write-Output "step: $Message" }

function Get-FileSha([string]$Path) {
    (Get-FileHash -Algorithm SHA256 -Path $Path).Hash.ToLowerInvariant()
}

function Get-AgentProcesses {
    @(Get-CimInstance -ClassName Win32_Process -Filter "Name = 'agent.exe'" |
        Where-Object { $_.ExecutablePath -eq $Exe })
}

# The session the agent must run in: the logged-on user's, where explorer.exe
# (the session shell since provision/30-steam.ps1) runs. Never assumed to be
# 1, and $null before autologon has completed - the task cannot start the
# agent then, and a probe would reject a good binary.
function Get-InteractiveSession {
    $shell = @(Get-CimInstance -ClassName Win32_Process -Filter "Name = 'explorer.exe'" |
        Where-Object { $_.SessionId -gt 0 })
    if ($shell.Count -eq 0) { return $null }
    return $shell[0].SessionId
}

function Get-Supervisor {
    $all = @(Get-AgentProcesses)
    $ids = @($all | ForEach-Object { $_.ProcessId })
    @($all | Where-Object { $ids -notcontains $_.ParentProcessId -and $_.SessionId -eq $Session })
}

function Test-Connected([int]$ProcessId, $Endpoint) {
    $hits = @(Get-NetTCPConnection -State Established -ErrorAction SilentlyContinue |
        Where-Object {
            $_.OwningProcess -eq $ProcessId -and $_.RemotePort -eq $Endpoint.Port -and
            $Endpoint.Addresses -contains [string]$_.RemoteAddress
        })
    $hits.Count -gt 0
}

# The endpoint the agent must reach, from the launcher that really runs.
function Read-Endpoint {
    if (-not (Test-Path $Launcher)) { return $null }
    $text = Get-Content -Path $Launcher -Raw -Encoding UTF8
    $m = [regex]::Match($text, "(?m)^\s*\`$env:SIGNALING_URL\s*=\s*'wss?://([^:/']+):(\d+)")
    if (-not $m.Success) { return $null }
    $hostName = $m.Groups[1].Value
    $addresses = @()
    $parsed = $null
    if ([System.Net.IPAddress]::TryParse($hostName, [ref]$parsed)) {
        $addresses = @($parsed.ToString())
    } else {
        $addresses = @([System.Net.Dns]::GetHostAddresses($hostName) | ForEach-Object { $_.ToString() })
    }
    New-Object psobject -Property @{
        Host = $hostName; Port = [int]$m.Groups[2].Value; Addresses = $addresses
    }
}

function Test-Listening($Endpoint) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $pending = $client.BeginConnect($Endpoint.Host, $Endpoint.Port, $null, $null)
        if (-not $pending.AsyncWaitHandle.WaitOne(3000)) { return $false }
        $client.EndConnect($pending)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

# A healthy agent right now, without waiting: used to decide whether an
# up-to-date agent needs starting.
function Test-RunningNow($Endpoint) {
    $sup = @(Get-Supervisor)
    if ($sup.Count -ne 1) { return $false }
    Test-Connected $sup[0].ProcessId $Endpoint
}

# The probe after a start; returns $null when healthy, else why not.
function Test-Health($Endpoint) {
    $deadline = (Get-Date).AddSeconds($StartTimeoutS)
    $pid0 = $null
    while ((Get-Date) -lt $deadline) {
        $fresh = Test-Path $SessionFile
        $sup = @(Get-Supervisor)
        if ($fresh -and $sup.Count -eq 1 -and (Test-Connected $sup[0].ProcessId $Endpoint)) {
            $pid0 = $sup[0].ProcessId
            break
        }
        Start-Sleep -Milliseconds $PollMs
    }
    if ($null -eq $pid0) {
        $sup = @(Get-Supervisor)
        if (-not (Test-Path $SessionFile)) {
            return "run-agent.ps1 did not report a session within $StartTimeoutS s (the task did not run it)"
        }
        if ($sup.Count -eq 0) { return "no agent supervisor is running $StartTimeoutS s after the start" }
        if ($sup.Count -gt 1) { return "$($sup.Count) agent supervisors are running, expected one" }
        return "the supervisor (PID $($sup[0].ProcessId)) holds no connection to $($Endpoint.Host):$($Endpoint.Port) after $StartTimeoutS s"
    }
    Start-Sleep -Seconds $StableS
    $sup = @(Get-Supervisor)
    if ($sup.Count -ne 1 -or $sup[0].ProcessId -ne $pid0) {
        return "the supervisor (PID $pid0) did not survive the $StableS s stability window"
    }
    if (-not (Test-Connected $pid0 $Endpoint)) {
        return "the supervisor (PID $pid0) lost its connection to $($Endpoint.Host):$($Endpoint.Port) within $StableS s"
    }
    return $null
}

# Stop the task, then the processes; returns $null once none is left.
function Stop-Agent {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    foreach ($p in @(Get-Supervisor)) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    $deadline = (Get-Date).AddSeconds($StopTimeoutS)
    while ((Get-Date) -lt $deadline) {
        $left = @(Get-AgentProcesses)
        if ($left.Count -eq 0) {
            $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
            if ($task -and $task.State -eq 'Running') {
                Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
            } else {
                return $null
            }
        }
        foreach ($p in $left) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Milliseconds $PollMs
    }
    $left = @(Get-AgentProcesses)
    return "$($left.Count) agent.exe process(es) still running $StopTimeoutS s after the stop"
}

# The session file is removed first, as 40-agent.ps1 does: its presence then
# proves THIS start ran run-agent.ps1. Comparing its time with the start's
# would depend on the file system's timestamp granularity.
function Start-Agent {
    Remove-Item -Path $SessionFile -Force -ErrorAction SilentlyContinue
    Start-ScheduledTask -TaskName $TaskName
}

# Put the binary held in $From back as agent.exe, keep what was there as
# agent.exe.rejected, start it and probe it. Used by the automatic rollback
# and by the operator's -Rollback.
function Restore-Agent([string]$From, [string]$Why) {
    $stopWhy = Stop-Agent
    if ($null -ne $stopWhy) {
        Finish 50 'rollback-failed' "$Why; the agent could not be stopped for the rollback: $stopWhy"
    }
    [System.IO.File]::Replace($From, $Exe, $Rejected)
    Start-Agent
    $back = Test-Health $endpoint
    if ($null -ne $back) {
        Finish 50 'rollback-failed' "$Why; the previous binary is back in place but fails the probe too ($back)"
    }
    Finish 40 'rolled-back' "$Why; the previous agent $(Get-FileSha $Exe) runs again, the rejected binary is $Rejected"
}

# --- 1. one pass at a time --------------------------------------------------
$mutex = New-Object System.Threading.Mutex($false, 'Global\nivuus-agent-update')
if (-not $mutex.WaitOne(0)) {
    Finish 20 'deferred' 'another agent update is running in this guest'
}
$swapped = $false
try {
    # --- 2. provisioned and logged on? --------------------------------------
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not (Test-Path $Exe) -or -not $task) {
        Finish 20 'deferred' "the guest is not provisioned with an agent yet ($Exe or task $TaskName missing)"
    }
    $Session = Get-InteractiveSession
    if ($null -eq $Session) {
        Finish 20 'deferred' 'nobody is logged on yet (no explorer.exe in an interactive session): the task could not start the agent'
    }

    # --- 3. what the probe will measure -------------------------------------
    $endpoint = Read-Endpoint
    if ($null -eq $endpoint) {
        Finish 30 'refused' "no SIGNALING_URL ws://host:port line in $Launcher, so no health check is possible; nothing was changed"
    }
    $want = $Sha256.ToLowerInvariant()
    $current = Get-FileSha $Exe

    # --- the operator's rollback --------------------------------------------
    if ($Rollback) {
        if ($current -ne $want) {
            Finish 30 'refused' "agent.exe is $current, not the rejected ${want}: nothing to roll back"
        }
        if (-not (Test-Path $Previous)) {
            Finish 30 'refused' "no $Previous to roll back to"
        }
        if (-not (Test-Listening $endpoint)) {
            Finish 20 'deferred' "the platform at $($endpoint.Host):$($endpoint.Port) accepts no connection"
        }
        Restore-Agent $Previous "desk $DeskVersion ($want) rejected by the operator"
    }

    # --- 4. already current -------------------------------------------------
    if ($current -eq $want -and (Test-RunningNow $endpoint)) {
        Remove-Item -Path $New -Force -ErrorAction SilentlyContinue
        Finish 10 'already' "agent.exe is already desk $DeskVersion ($want) and runs"
    }

    # --- 5. a platform to check against -------------------------------------
    if (-not (Test-Listening $endpoint)) {
        Finish 20 'deferred' "the platform at $($endpoint.Host):$($endpoint.Port) accepts no connection: a health check now would reject a good binary"
    }

    if ($current -eq $want) {
        Remove-Item -Path $New -Force -ErrorAction SilentlyContinue
        Step "agent.exe is already desk $DeskVersion but no healthy supervisor runs: starting it"
        $null = Stop-Agent
        Start-Agent
        $why = Test-Health $endpoint
        if ($null -ne $why) {
            Finish 50 'unhealthy' "agent.exe is already desk $DeskVersion but does not pass the probe: $why"
        }
        Finish 10 'already' "agent.exe is already desk $DeskVersion ($want); it was not running and was started"
    }
    $wasHealthy = Test-RunningNow $endpoint

    # --- 6. stage on C: and verify the copy ---------------------------------
    if (-not $Source) {
        Finish 30 'refused' 'no -Source binary given'
    }
    Copy-Item -Path $Source -Destination $New -Force
    $staged = Get-FileSha $New
    if ($staged -ne $want) {
        Remove-Item -Path $New -Force -ErrorAction SilentlyContinue
        Finish 30 'refused' "the copy of $Source has sha256 $staged, the manifest says $want (desk $DeskVersion); it was removed, the running agent was not touched"
    }
    Step "staged desk $DeskVersion ($want) as $New; previous agent sha256 $current, healthy before the swap: $wasHealthy"

    # --- 7. stop ------------------------------------------------------------
    $why = Stop-Agent
    if ($null -ne $why) {
        Start-Agent
        Finish 30 'refused' "$why; the binary was not swapped and the task was started again"
    }

    # --- 8. swap, keeping one rollback copy ---------------------------------
    [System.IO.File]::Replace($New, $Exe, $Previous)
    $swapped = $true
    Step "swapped: $Exe is desk $DeskVersion, the previous binary is $Previous"

    # --- 9. start and probe -------------------------------------------------
    Start-Agent
    $why = Test-Health $endpoint
    if ($null -eq $why) {
        Remove-Item -Path $Rejected -Force -ErrorAction SilentlyContinue
        Finish 0 'updated' "agent.exe $current -> $want (desk $DeskVersion), healthy; rollback copy $Previous"
    }

    # --- 10. roll back ------------------------------------------------------
    Step "desk $DeskVersion failed the probe: $why; rolling back"
    Restore-Agent $Previous "desk $DeskVersion ($want) failed the probe ($why)"
}
catch {
    # Anything that threw (a locked file, the Task Scheduler refusing a
    # start) must not leave the guest without an agent: restore the previous
    # binary if the swap happened, and start the task in every case.
    $err = $_.Exception.Message
    Write-Output "step: error: $err"
    try {
        if ($swapped -and (Test-Path $Previous)) {
            $null = Stop-Agent
            [System.IO.File]::Replace($Previous, $Exe, $Rejected)
        }
        Remove-Item -Path $New -Force -ErrorAction SilentlyContinue
        Start-Agent
    } catch {
        Finish 50 'rollback-failed' "$err; and the recovery failed too: $($_.Exception.Message)"
    }
    if ($swapped) {
        Finish 40 'rolled-back' "$err; the previous binary was put back and its task started"
    }
    Finish 30 'refused' "$err; agent.exe was not swapped, the task was started"
}
finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
