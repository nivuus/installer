<#
    console/guest/update-agent.ps1 against a fake guest (fake_guest_agent.ps1).

    Run: pwsh -NoProfile -File console/tests/test_update_agent.ps1
    (console/Makefile's test-guest-ps target runs it in a pwsh container).
    Exit 0 when every check holds, 1 otherwise.

    Each case builds a fresh guest under a temporary directory: an agent
    directory with agent.exe and a run-agent.ps1 whose SIGNALING_URL points
    at a real listening socket on 127.0.0.1, a state directory, and a staged
    binary standing for the one the host put on the Console share.
#>
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Script = Join-Path (Split-Path -Parent $Here) 'guest/update-agent.ps1'
. (Join-Path $Here 'fake_guest_agent.ps1')

$failures = New-Object System.Collections.ArrayList
function Check([string]$Label, $Got, $Want) {
    if ($Got -ne $Want) { [void]$failures.Add("${Label}: got '$Got', want '$Want'") }
}

# A missing file is a failed check, never an exception that ends the run.
function Read-Text([string]$Path) {
    if (Test-Path $Path) { return (Get-Content -Path $Path -Raw) }
    return '<missing>'
}

function Sha([string]$Path) { (Get-FileHash -Algorithm SHA256 -Path $Path).Hash.ToLowerInvariant() }

$listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, 0)
$listener.Start()
$port = $listener.LocalEndpoint.Port

function New-Guest([string]$Installed, [string]$Staged, [switch]$NoListener) {
    $root = Join-Path ([IO.Path]::GetTempPath()) ("guest-" + [guid]::NewGuid())
    $agent = Join-Path $root 'agent'; $state = Join-Path $root 'state'; $share = Join-Path $root 'share'
    New-Item -ItemType Directory -Force -Path $agent, $state, $share | Out-Null
    Set-Content -Path (Join-Path $agent 'agent.exe') -Value $Installed -NoNewline
    $p = if ($NoListener) { 1 } else { $port }
    Set-Content -Path (Join-Path $agent 'run-agent.ps1') -Encoding UTF8 -Value @(
        "`$env:SIGNALING_URL = 'ws://127.0.0.1:$p'",
        "`$env:AGENT_SECRET  = 'not-read-by-the-update'")
    $src = Join-Path $share 'agent-new.exe'
    Set-Content -Path $src -Value $Staged -NoNewline
    $Fake.Exe = Join-Path $agent 'agent.exe'; $Fake.StateDir = $state; $Fake.Port = $p
    $Fake.TaskRegistered = $true; $Fake.TaskState = 'Ready'; $Fake.Looks = 0
    $Fake.Procs.Clear(); $Fake.Conns.Clear(); $Fake.Events.Clear(); $Fake.Unkillable = @()
    $Fake.Session = 1; $Fake.LoggedOn = $true; $Fake.StartThrows = 0
    Fake-Boot
    $Fake.Events.Clear()
    [pscustomobject]@{ Root = $root; Agent = $agent; State = $state; Source = $src; Exe = $Fake.Exe }
}

function Run-Update($G, [string]$Sha, [switch]$Rollback, [hashtable]$Extra = @{}) {
    if (-not $Sha) { $Sha = Sha $G.Source }
    $out = & $Script -Source $G.Source -Sha256 $Sha -DeskVersion '9.9.9' -Rollback:$Rollback `
        -AgentDir $G.Agent -StateDir $G.State -StopTimeoutS 2 -StartTimeoutS 2 -StableS 1 -PollMs 50 @Extra
    [pscustomobject]@{ Code = $LASTEXITCODE; Out = ($out -join "`n"); Last = @($out)[-1] }
}

function Supervisors { @($Fake.Procs | Where-Object { $_.ParentProcessId -eq 7 }).Count }

# --- the nominal swap ---------------------------------------------------------
$g = New-Guest 'good v1' 'good v2'
$r = Run-Update $g
Check 'swap: exit code' $r.Code 0
Check 'swap: result line' ($r.Last -like 'RESULT updated *') $true
Check 'swap: agent.exe is the new binary' (Read-Text $g.Exe) 'good v2'
Check 'swap: the previous binary is kept once' (Read-Text "$($g.Exe).previous") 'good v1'
Check 'swap: no staged copy is left' (Test-Path "$($g.Exe).new") $false
Check 'swap: exactly one supervisor runs' (Supervisors) 1
Check 'swap: the old processes were killed, not left beside the new' ($Fake.Procs.Count) 2
Check 'swap: the task was stopped before the agent was killed' `
    ([array]::IndexOf($Fake.Events.ToArray(), 'stop-task') -lt [array]::IndexOf($Fake.Events.ToArray(), 'kill 1000')) $true
Check 'swap: run-agent.ps1 is untouched' ((Read-Text (Join-Path $g.Agent 'run-agent.ps1')) -match 'AGENT_SECRET') $true

# --- idempotence ----------------------------------------------------------------
$Fake.Events.Clear()
$r = Run-Update $g
Check 'second pass: already current' $r.Code 10
Check 'second pass: nothing stopped or started' ($Fake.Events.Count) 0

# --- already current but not running: started, nothing swapped ------------------
$g = New-Guest 'good v2' 'good v2'
Fake-Remove 1000; Fake-Remove 1001; $Fake.Procs.Clear(); $Fake.Conns.Clear()
$r = Run-Update $g
Check 'current but stopped: exit code' $r.Code 10
Check 'current but stopped: started again' (Supervisors) 1
Check 'current but stopped: no rollback copy made' (Test-Path "$($g.Exe).previous") $false

# --- a binary that does not match the manifest is never swapped in --------------
$g = New-Guest 'good v1' 'good v2'
$r = Run-Update $g ('0' * 64)
Check 'hash mismatch: refused' $r.Code 30
Check 'hash mismatch: agent.exe untouched' (Read-Text $g.Exe) 'good v1'
Check 'hash mismatch: the copy on C: was removed' (Test-Path "$($g.Exe).new") $false
Check 'hash mismatch: the running agent was not stopped' ($Fake.Events -contains 'stop-task') $false

# --- unhealthy new binaries roll back --------------------------------------------
foreach ($bad in 'crash', 'noconnect', 'flaky') {
    $g = New-Guest 'good v1' "$bad v2"
    $r = Run-Update $g
    Check "${bad}: rolled back" $r.Code 40
    Check "${bad}: the previous binary is back" (Read-Text $g.Exe) 'good v1'
    Check "${bad}: the rejected binary is kept for diagnosis" (Read-Text "$($g.Exe).rejected") "$bad v2"
    Check "${bad}: a healthy agent runs again" (Supervisors) 1
    Check "${bad}: the result names the failure" ($r.Last -like 'RESULT rolled-back *') $true
}

# --- the previous binary was already broken: said, never hidden ------------------
$g = New-Guest 'noconnect v1' 'crash v2'
$r = Run-Update $g
Check 'both broken: rollback-failed' $r.Code 50
Check 'both broken: the previous binary is still restored' (Read-Text $g.Exe) 'noconnect v1'

# --- a broken old agent does not block a good new one ----------------------------
$g = New-Guest 'noconnect v1' 'good v2'
$r = Run-Update $g
Check 'fixing release: updated' $r.Code 0
Check 'fixing release: healthy before the swap is reported false' ($r.Out -match 'healthy before the swap: False') $true

# --- deferrals: nothing touched ---------------------------------------------------
$g = New-Guest 'good v1' 'good v2' -NoListener
$r = Run-Update $g
Check 'platform down: deferred' $r.Code 20
Check 'platform down: agent.exe untouched' (Read-Text $g.Exe) 'good v1'
Check 'platform down: nothing staged' (Test-Path "$($g.Exe).new") $false

$g = New-Guest 'good v1' 'good v2'
$Fake.TaskRegistered = $false
$r = Run-Update $g
Check 'not provisioned: deferred' $r.Code 20

$g = New-Guest 'good v1' 'good v2'
Set-Content -Path (Join-Path $g.Agent 'run-agent.ps1') -Value '# no endpoint here'
$r = Run-Update $g
Check 'no endpoint in the launcher: refused' $r.Code 30
Check 'no endpoint in the launcher: agent.exe untouched' (Read-Text $g.Exe) 'good v1'

# --- an agent that cannot be stopped is never swapped under ------------------------
$g = New-Guest 'good v1' 'good v2'
$Fake.Unkillable = @($Fake.Procs | ForEach-Object { $_.ProcessId })
$r = Run-Update $g
Check 'unkillable: refused' $r.Code 30
Check 'unkillable: agent.exe untouched' (Read-Text $g.Exe) 'good v1'

# --- one pass at a time -----------------------------------------------------------
$g = New-Guest 'good v1' 'good v2'
# Held from another runspace (another thread), as a second pass would hold it.
$ps = [powershell]::Create().AddScript({
    $m = New-Object System.Threading.Mutex($false, 'Global\nivuus-agent-update')
    [void]$m.WaitOne(); Start-Sleep -Seconds 5; $m.ReleaseMutex()
})
$handle = $ps.BeginInvoke()
Start-Sleep -Milliseconds 500
$r = Run-Update $g
Check 'concurrent pass: deferred' $r.Code 20
Check 'concurrent pass: agent.exe untouched' (Read-Text $g.Exe) 'good v1'
[void]$ps.EndInvoke($handle); $ps.Dispose()

# --- a start that throws after the swap: the previous agent is put back ----------
$g = New-Guest 'good v1' 'good v2'
$Fake.StartThrows = 1
$r = Run-Update $g
Check 'start throws: rolled back' $r.Code 40
Check 'start throws: the previous binary is back' (Read-Text $g.Exe) 'good v1'
Check 'start throws: an agent runs again' (Supervisors) 1

# --- every start throws: said, never a silent exit 1 ------------------------------
$g = New-Guest 'good v1' 'good v2'
$Fake.StartThrows = 5
$r = Run-Update $g
Check 'starts keep throwing: rollback-failed' $r.Code 50
Check 'starts keep throwing: the previous binary is still restored' (Read-Text $g.Exe) 'good v1'

# --- the interactive session is measured, not assumed to be 1 ----------------------
$g = New-Guest 'good v1' 'good v2'
$Fake.Session = 2
Fake-Remove 1000; $Fake.Procs.Clear(); $Fake.Conns.Clear(); Fake-Boot; $Fake.Events.Clear()
$r = Run-Update $g
Check 'session 2: updated' $r.Code 0

# --- nobody logged on yet: deferred, nothing touched ----------------------------------
$g = New-Guest 'good v1' 'good v2'
$Fake.LoggedOn = $false
$r = Run-Update $g
Check 'not logged on: deferred' $r.Code 20
Check 'not logged on: agent.exe untouched' (Read-Text $g.Exe) 'good v1'

# --- current but stopped while the platform is down: deferred, not 'unhealthy' --------
$g = New-Guest 'good v2' 'good v2' -NoListener
$Fake.Procs.Clear(); $Fake.Conns.Clear()
$r = Run-Update $g
Check 'current, stopped, platform down: deferred' $r.Code 20

# --- the operator's rollback --------------------------------------------------------
$g = New-Guest 'good v1' 'good v2'
$r = Run-Update $g
$r = Run-Update $g (Sha $g.Source) -Rollback
Check 'operator rollback: rolled back' $r.Code 40
Check 'operator rollback: the previous binary is back' (Read-Text $g.Exe) 'good v1'
Check 'operator rollback: the rejected one is kept' (Read-Text "$($g.Exe).rejected") 'good v2'
$r = Run-Update $g (Sha $g.Source) -Rollback
Check 'operator rollback twice: refused, nothing to roll back' $r.Code 30
Check 'operator rollback twice: agent.exe untouched' (Read-Text $g.Exe) 'good v1'

# --- the launcher and its data: delivered, verified, rolled back together ---------------
# A staged launcher and agent-env.psd1 on the share, as agent_sync.py puts them.
function Stage-Launcher($G, [string]$Launcher, [int]$Port = $port) {
    $l = Join-Path (Split-Path -Parent $G.Source) 'run-agent.ps1'
    $i = Join-Path (Split-Path -Parent $G.Source) 'agent-env.psd1'
    Set-Content -Path $l -Value $Launcher -Encoding ASCII
    Set-Content -Path $i -Encoding ASCII -Value @(
        '@{', "    SignalingUrl = 'ws://127.0.0.1:$Port'", "    AgentVm = 'vm-1'",
        "    AgentSecret = 'secret-1'", '}')
    @{ LauncherSource = $l; LauncherSha256 = (Sha $l); IdentitySource = $i; IdentitySha256 = (Sha $i) }
}
$launcherPath = { param($G) Join-Path $G.Agent 'run-agent.ps1' }
$identityPath = { param($G) Join-Path $G.Agent 'agent-env.psd1' }

$g = New-Guest 'good v1' 'good v1'
$legacy = Read-Text (& $launcherPath $g)
$x = Stage-Launcher $g '# launcher v2'
$r = Run-Update $g -Extra $x
Check 'launcher: updated' $r.Code 0
Check 'launcher: run-agent.ps1 is the staged one' (Sha (& $launcherPath $g)) $x.LauncherSha256
Check 'launcher: agent-env.psd1 is the staged one' (Sha (& $identityPath $g)) $x.IdentitySha256
Check 'launcher: the hand-edited launcher is kept once' (Read-Text "$(& $launcherPath $g).previous") $legacy
Check 'launcher: a part the guest never had has no .previous' (Test-Path "$(& $identityPath $g).previous") $false
Check 'launcher: an unchanged binary is not swapped' (Test-Path "$($g.Exe).previous") $false
Check 'launcher: a healthy agent runs' (Supervisors) 1
Check 'launcher: no output line carries the secret' ($r.Out -match 'secret-1') $false
$Fake.Events.Clear()
$r = Run-Update $g -Extra $x
Check 'launcher, second pass: already current' $r.Code 10
Check 'launcher, second pass: nothing stopped or started' ($Fake.Events.Count) 0

$g = New-Guest 'good v1' 'good v1'
$x = Stage-Launcher $g '# BROKEN-LAUNCHER'
$r = Run-Update $g -Extra $x
Check 'broken launcher: rolled back' $r.Code 40
Check 'broken launcher: the previous launcher is back' (Read-Text (& $launcherPath $g)) $legacy
Check 'broken launcher: kept as rejected' ((Read-Text "$(& $launcherPath $g).rejected") -match 'BROKEN') $true
Check 'broken launcher: the new agent-env.psd1 is withdrawn' (Test-Path (& $identityPath $g)) $false
Check 'broken launcher: and kept as rejected' (Test-Path "$(& $identityPath $g).rejected") $true
Check 'broken launcher: a healthy agent runs again' (Supervisors) 1

$g = New-Guest 'good v1' 'good v1'
$x = Stage-Launcher $g '# launcher v2'
$x.IdentitySha256 = '0' * 64
$r = Run-Update $g -Extra $x
Check 'identity digest mismatch: refused' $r.Code 30
Check 'identity digest mismatch: launcher untouched' (Read-Text (& $launcherPath $g)) $legacy
Check 'identity digest mismatch: no staged copy left' (@(Get-ChildItem $g.Agent -Filter '*.new').Count) 0
Check 'identity digest mismatch: the agent was not stopped' ($Fake.Events -contains 'stop-task') $false

# The endpoint comes from the agent-env.psd1 being installed when the
# launcher in place carries none.
$g = New-Guest 'good v1' 'good v1'
Set-Content -Path (& $launcherPath $g) -Value '# no endpoint here'
$x = Stage-Launcher $g '# launcher v2'
$r = Run-Update $g -Extra $x
Check 'endpoint from the staged identity: updated' $r.Code 0

# --- retention: only the parts, their .previous and .rejected are kept -----------------
function Add-Strays($G) {
    foreach ($n in 'agent.exe.sauvegarde-lot17', 'agent.exe.copie-nommee-avant-lot32',
                   'run-agent.ps1.bak-vars-only', 'agent-env.psd1.old', 'agent.exe.new',
                   'agent.exe.previous', 'agent.exe.rejected', 'notes.txt') {
        Set-Content -Path (Join-Path $G.Agent $n) -Value 'x'
    }
}
$kept = 'agent.exe,agent.exe.previous,agent.exe.rejected,notes.txt,run-agent.ps1'

$g = New-Guest 'good v2' 'good v2'
Add-Strays $g
$r = Run-Update $g
Check 'retention on an already-current pass: exit' $r.Code 10
Check 'retention: only the keep-set is left' ((Get-ChildItem $g.Agent | Sort-Object Name | ForEach-Object { $_.Name }) -join ',') $kept
Check 'retention: the removed files are named' ($r.Out -match 'retention removed: .*agent\.exe\.sauvegarde-lot17') $true

$g = New-Guest 'good v2' 'good v2'
Add-Strays $g
$r = & $Script -Sha256 (Sha $g.Exe) -DeskVersion '9.9.9' -Prune -AgentDir $g.Agent -StateDir $g.State
Check '-Prune: exit' $LASTEXITCODE 0
Check '-Prune: result' (@($r)[-1] -like 'RESULT pruned *') $true
Check '-Prune: only the keep-set is left' ((Get-ChildItem $g.Agent | Sort-Object Name | ForEach-Object { $_.Name }) -join ',') $kept
Check '-Prune: the agent was neither stopped nor started' ($Fake.Events.Count) 0

$g = New-Guest 'good v2' 'good v2'
Add-Strays $g
$Fake.TaskRegistered = $false
$r = & $Script -Sha256 (Sha $g.Exe) -DeskVersion '9.9.9' -Prune -AgentDir $g.Agent -StateDir $g.State
Check '-Prune on a guest not provisioned: deferred' $LASTEXITCODE 20
Check '-Prune on a guest not provisioned: nothing removed' (Test-Path (Join-Path $g.Agent 'agent.exe.new')) $true

$listener.Stop()
if ($failures.Count -gt 0) {
    $failures | ForEach-Object { Write-Output "FAIL $_" }
    exit 1
}
Write-Output 'test_update_agent: all checks passed'
exit 0
