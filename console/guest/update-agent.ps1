<#
    Bring the desk agent of an ALREADY PROVISIONED guest to what the host
    wants, as one guest-side transaction. Run by console/guest/agent_sync.py
    on the host, through WinRM, from the Console share where the host staged
    this script and the files it delivers:

        powershell -NoProfile -ExecutionPolicy Bypass -File <share>\update-agent.ps1 `
            -Sha256 <sha256> -DeskVersion <v> [-Source <share>\agent-<sha256>.exe] `
            [-LauncherSource <share>\run-agent.ps1 -LauncherSha256 <sha256>] `
            [-IdentitySource <share>\agent-env.psd1 -IdentitySha256 <sha256>]
        ... -Sha256 <rejected sha256> -DeskVersion <v> -Rollback
        ... -Sha256 <sha256> -DeskVersion <v> -Prune

    It owns three files of C:\nivuus\agent, the PARTS: agent.exe (desk's
    binary), run-agent.ps1 (the launcher, code from this repository) and
    agent-env.psd1 (the launcher's data: platform URL and enrolment, rendered
    from desk's environment file - console/agent_identity.py). Each part
    keeps exactly one rollback copy (<part>.previous) and the last copy
    rejected by the probe (<part>.rejected); the scheduled task is never
    touched, and the agent is restarted through it, so it comes back in
    session 1 the way every logon starts it.

    RETENTION is this script's too: any other "<part>.<suffix>" in that
    directory (hand-made backups, an interrupted agent.exe.new) is removed at
    the end of every pass that leaves a healthy agent, and by -Prune alone.
    Nothing outside the three part names is ever touched.

    ONE transaction in the guest rather than WinRM calls driven from the
    host: the window without an agent must not depend on the host staying
    alive. Everything slow (copy, hash) happens while the old agent runs.

      1. a named mutex: two passes never interleave.
      2. nothing provisioned yet (no agent.exe or no task) -> DEFERRED; nobody
         logged on yet (a cold boot answers WinRM before autologon) ->
         DEFERRED.
      3. the platform endpoint, from the agent-env.psd1 this pass installs,
         else the installed one, else the SIGNALING_URL line of a launcher
         older than agent-env.psd1. None -> REFUSED.
      4. every part already as wanted and the agent healthy -> done.
      5. the platform does not accept connections -> DEFERRED (a probe now
         would reject good parts). Every part as wanted but no agent
         running -> start it, and stop there.
      6. copy each differing part to <part>.new on C: and hash THAT copy (the
         share is writable by the guest, its file proves nothing).
      7. stop the task, then every agent.exe at this path, and wait.
      8. [IO.File]::Replace each: <part>.new becomes <part>, the old one
         <part>.previous (a part the guest never had is simply moved in).
      9. start the task, then the health probe (below).
     10. unhealthy -> roll back every swapped part: the new one is kept as
         <part>.rejected, <part>.previous goes back, start, probe again.
     Anything that throws after the stop is caught: swapped parts go back
     and the task is started in every case.

    -Rollback (agent_sync.py --reject): the operator found the new agent
    broken in a way the probe cannot see. agent.exe must still be the
    rejected -Sha256; agent.exe.previous goes back in place as in step 10.

    THE HEALTH PROBE: run-agent.ps1 wrote agent-session.txt for this start
    (removed before every start), one supervisor (an agent.exe at this path
    whose parent is not an agent.exe) runs in the logged-on session, holds an
    ESTABLISHED TCP connection to the platform endpoint, and the same PID
    still does after the stability window. It does NOT prove capture, audio,
    microphone or gamepad, nor that the platform ACCEPTED the enrolment: a
    wrong AgentSecret is caught only if the platform closes the connection.

    Exit codes (the host maps them, see agent_sync.py):
      0 updated or pruned   10 already current   20 deferred   30 refused
      40 rolled back (the previous parts run again)
      50 rollback failed: the previous parts are back but fail the probe too
    The last line of output is always "RESULT <word> <detail>". No line ever
    carries the content of agent-env.psd1.

    Windows PowerShell 5.1 syntax only: no ternary, no ?? / ?., no ::new().
#>
param(
    [Parameter(Mandatory = $true)][string]$Sha256,
    [Parameter(Mandatory = $true)][string]$DeskVersion,
    [string]$Source,
    [string]$LauncherSource,
    [string]$LauncherSha256,
    [string]$IdentitySource,
    [string]$IdentitySha256,
    [switch]$Rollback,
    [switch]$Prune,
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
$Launcher = Join-Path $AgentDir 'run-agent.ps1'
$IdentityFile = Join-Path $AgentDir 'agent-env.psd1'
$SessionFile = Join-Path $StateDir 'agent-session.txt'
# The files retention removes. agent_sync_guest.py's probe lists the same
# set; test_console_agent_sync.py pins the two patterns equal.
$StrayPattern = '^(agent\.exe|run-agent\.ps1|agent-env\.psd1)\.(?!(previous|rejected)$).+$'

function New-Part([string]$Path, [string]$From, [string]$Want) {
    New-Object psobject -Property @{
        Path = $Path; Name = (Split-Path -Leaf $Path); From = $From
        Want = $Want.ToLowerInvariant(); Had = $false }
}
$Parts = @(New-Part $Exe $Source $Sha256)
if ($LauncherSha256) { $Parts += New-Part $Launcher $LauncherSource $LauncherSha256 }
if ($IdentitySha256) { $Parts += New-Part $IdentityFile $IdentitySource $IdentitySha256 }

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
# The endpoint the agent must reach: from the agent-env.psd1 this pass
# installs, else the installed one, else a launcher older than agent-env.psd1
# that carried its own SIGNALING_URL line.
function Read-Endpoint {
    $url = $null
    foreach ($data in @($IdentitySource, $IdentityFile)) {
        if ($data -and (Test-Path $data)) {
            $url = (Import-PowerShellDataFile -Path $data).SignalingUrl
            break
        }
    }
    if (-not $url -and (Test-Path $Launcher)) {
        $text = Get-Content -Path $Launcher -Raw -Encoding UTF8
        $m = [regex]::Match($text, "(?m)^\s*\`$env:SIGNALING_URL\s*=\s*'(wss?://[^']+)'")
        if ($m.Success) { $url = $m.Groups[1].Value }
    }
    $m = [regex]::Match([string]$url, '^wss?://([^:/]+):(\d+)')
    if (-not $m.Success) { return $null }
    $hostName = $m.Groups[1].Value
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

function Test-PartCurrent($Part) {
    (Test-Path $Part.Path) -and ((Get-FileSha $Part.Path) -eq $Part.Want)
}

function Remove-Strays {
    $gone = @()
    foreach ($f in @(Get-ChildItem -LiteralPath $AgentDir -File | Where-Object { $_.Name -match $StrayPattern })) {
        Remove-Item -LiteralPath $f.FullName -Force
        $gone += $f.Name
    }
    if ($gone.Count -gt 0) { Step "retention removed: $($gone -join ', ')" }
}

# Put back every swapped part (its .previous, or nothing for a part the guest
# never had), keep the refused one as .rejected, start and probe.
function Restore-Parts($Swapped, [string]$Why) {
    $stopWhy = Stop-Agent
    if ($null -ne $stopWhy) {
        Finish 50 'rollback-failed' "$Why; the agent could not be stopped for the rollback: $stopWhy"
    }
    foreach ($p in $Swapped) {
        if ($p.Had) { [System.IO.File]::Replace("$($p.Path).previous", $p.Path, "$($p.Path).rejected") }
        else { Move-Item -LiteralPath $p.Path -Destination "$($p.Path).rejected" -Force }
    }
    Start-Agent
    $back = Test-Health $endpoint
    if ($null -ne $back) {
        Finish 50 'rollback-failed' "$Why; the previous parts are back in place but fail the probe too ($back)"
    }
    Finish 40 'rolled-back' "$Why; the previous agent $(Get-FileSha $Exe) runs again, the refused parts are kept as .rejected"
}

# --- 1. one pass at a time --------------------------------------------------
$mutex = New-Object System.Threading.Mutex($false, 'Global\nivuus-agent-update')
if (-not $mutex.WaitOne(0)) {
    Finish 20 'deferred' 'another agent update is running in this guest'
}
$swapped = @()
try {
    # --- 2. provisioned and logged on? --------------------------------------
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not (Test-Path $Exe) -or -not $task) {
        Finish 20 'deferred' "the guest is not provisioned with an agent yet ($Exe or task $TaskName missing)"
    }
    if ($Prune) {
        Remove-Strays
        Finish 0 'pruned' "only the current parts and their .previous / .rejected copies are left in $AgentDir"
    }
    $Session = Get-InteractiveSession
    if ($null -eq $Session) {
        Finish 20 'deferred' 'nobody is logged on yet (no explorer.exe in an interactive session): the task could not start the agent'
    }

    # --- 3. what the probe will measure -------------------------------------
    $endpoint = Read-Endpoint
    if ($null -eq $endpoint) {
        Finish 30 'refused' "no platform endpoint in agent-env.psd1 nor in $Launcher, so no health check is possible; nothing was changed"
    }
    $current = Get-FileSha $Exe

    # --- the operator's rollback --------------------------------------------
    if ($Rollback) {
        $want = $Sha256.ToLowerInvariant()
        if ($current -ne $want) {
            Finish 30 'refused' "agent.exe is $current, not the rejected ${want}: nothing to roll back"
        }
        if (-not (Test-Path "$Exe.previous")) {
            Finish 30 'refused' "no $Exe.previous to roll back to"
        }
        if (-not (Test-Listening $endpoint)) {
            Finish 20 'deferred' "the platform at $($endpoint.Host):$($endpoint.Port) accepts no connection"
        }
        $Parts[0].Had = $true
        Restore-Parts @($Parts[0]) "desk $DeskVersion ($want) rejected by the operator"
    }

    # --- 4. already current -------------------------------------------------
    $changing = @($Parts | Where-Object { -not (Test-PartCurrent $_) })
    $names = ($changing | ForEach-Object { $_.Name }) -join ', '
    if ($changing.Count -eq 0 -and (Test-RunningNow $endpoint)) {
        Remove-Strays
        Finish 10 'already' "agent.exe is already desk $DeskVersion ($($Parts[0].Want)), its launcher is current, and it runs"
    }

    # --- 5. a platform to check against -------------------------------------
    if (-not (Test-Listening $endpoint)) {
        Finish 20 'deferred' "the platform at $($endpoint.Host):$($endpoint.Port) accepts no connection: a health check now would reject good parts"
    }
    if ($changing.Count -eq 0) {
        Step "every part is already current but no healthy supervisor runs: starting it"
        $null = Stop-Agent
        Start-Agent
        $why = Test-Health $endpoint
        if ($null -ne $why) {
            Finish 50 'unhealthy' "the parts are already current but the agent does not pass the probe: $why"
        }
        Remove-Strays
        Finish 10 'already' "agent.exe is already desk $DeskVersion; it was not running and was started"
    }
    $wasHealthy = Test-RunningNow $endpoint

    # --- 6. stage on C: and verify each copy --------------------------------
    foreach ($p in $changing) {
        if (-not $p.From) {
            Finish 30 'refused' "$($p.Name) differs from what the host wants but no source was given; nothing was changed"
        }
        Copy-Item -LiteralPath $p.From -Destination "$($p.Path).new" -Force
        $staged = Get-FileSha "$($p.Path).new"
        if ($staged -ne $p.Want) {
            foreach ($q in $changing) { Remove-Item -LiteralPath "$($q.Path).new" -Force -ErrorAction SilentlyContinue }
            Finish 30 'refused' "the copy of $($p.Name) has sha256 $staged, the host wants $($p.Want); it was removed, the running agent was not touched"
        }
    }
    Step "staged $names (desk $DeskVersion); previous agent sha256 $current, healthy before the swap: $wasHealthy"

    # --- 7. stop ------------------------------------------------------------
    $why = Stop-Agent
    if ($null -ne $why) {
        foreach ($q in $changing) { Remove-Item -LiteralPath "$($q.Path).new" -Force -ErrorAction SilentlyContinue }
        Start-Agent
        Finish 30 'refused' "$why; nothing was swapped and the task was started again"
    }

    # --- 8. swap, keeping one rollback copy per part ------------------------
    foreach ($p in $changing) {
        if (Test-Path $p.Path) {
            [System.IO.File]::Replace("$($p.Path).new", $p.Path, "$($p.Path).previous")
            $p.Had = $true
        } else {
            Move-Item -LiteralPath "$($p.Path).new" -Destination $p.Path
        }
        $swapped += $p
    }
    Step "swapped: $names; the replaced files are kept as .previous"

    # --- 9. start and probe -------------------------------------------------
    Start-Agent
    $why = Test-Health $endpoint
    if ($null -eq $why) {
        foreach ($p in $swapped) { Remove-Item -LiteralPath "$($p.Path).rejected" -Force -ErrorAction SilentlyContinue }
        Remove-Strays
        Finish 0 'updated' "$names now as wanted: agent.exe $current -> $(Get-FileSha $Exe) (desk $DeskVersion), healthy"
    }

    # --- 10. roll back ------------------------------------------------------
    Step "the new parts failed the probe: $why; rolling back"
    Restore-Parts $swapped "desk $DeskVersion ($names) failed the probe ($why)"
}
catch {
    # Anything that threw must not leave the guest without an agent: put the
    # swapped parts back, and start the task in every case.
    $err = $_.Exception.Message
    Write-Output "step: error: $err"
    try {
        if ($swapped.Count -gt 0) {
            $null = Stop-Agent
            foreach ($p in $swapped) {
                if ($p.Had) { [System.IO.File]::Replace("$($p.Path).previous", $p.Path, "$($p.Path).rejected") }
                else { Move-Item -LiteralPath $p.Path -Destination "$($p.Path).rejected" -Force }
            }
        }
        foreach ($p in $Parts) { Remove-Item -LiteralPath "$($p.Path).new" -Force -ErrorAction SilentlyContinue }
        Start-Agent
    } catch {
        Finish 50 'rollback-failed' "$err; and the recovery failed too: $($_.Exception.Message)"
    }
    if ($swapped.Count -gt 0) {
        Finish 40 'rolled-back' "$err; the previous parts were put back and the task started"
    }
    Finish 30 'refused' "$err; nothing was swapped, the task was started"
}
finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
