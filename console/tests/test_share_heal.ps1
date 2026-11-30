<#
    console/guest/share-heal.ps1 against fake share services.

    Run: pwsh -NoProfile -File console/tests/test_share_heal.ps1
    (console/Makefile's test-guest-ps target runs it in a pwsh container).
    Exit 0 when every check holds, 1 otherwise.

    A "share" is a temporary directory standing for its drive letter: present
    = mounted, absent = the letter is gone, as after a resume. Get-Service and
    Restart-Service are replaced by functions (they win over the cmdlets);
    restarting a service "mounts" its directory unless the case says not to.
#>
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Script = Join-Path (Split-Path -Parent $Here) 'guest/share-heal.ps1'

$failures = New-Object System.Collections.ArrayList
function Check([string]$Label, $Got, $Want) {
    if ($Got -ne $Want) { [void]$failures.Add("${Label}: got '$Got', want '$Want'") }
}

$Fake = @{ Root = $null; Services = @{}; Restarted = New-Object System.Collections.ArrayList
           NoMount = @(); Throws = @() }

function Get-Service([string]$Name, $ErrorAction) {
    $tag = $Name -replace '^NivuusShare_', ''
    if (-not $Fake.Services.ContainsKey($tag)) { return $null }
    [pscustomobject]@{ Name = $Name; Status = $Fake.Services[$tag] }
}

function Restart-Service([string]$Name, [switch]$Force) {
    $tag = $Name -replace '^NivuusShare_', ''
    [void]$Fake.Restarted.Add($tag)
    if ($Fake.Throws -contains $tag) { throw "Cannot start service $Name" }
    $Fake.Services[$tag] = 'Running'
    if ($Fake.NoMount -notcontains $tag) {
        New-Item -ItemType Directory -Force -Path (Join-Path $Fake.Root $tag) | Out-Null
        Set-Content -Path (Join-Path (Join-Path $Fake.Root $tag) 'entry') -Value 'x'
    }
}

# Tags mounted (a directory with one entry) or not; every service Running.
function New-Guest([string[]]$Mounted, [string[]]$Unmounted, [string[]]$NoService = @()) {
    $Fake.Root = Join-Path ([IO.Path]::GetTempPath()) ("shares-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Path $Fake.Root | Out-Null
    $Fake.Services = @{}; $Fake.Restarted.Clear(); $Fake.NoMount = @(); $Fake.Throws = @()
    foreach ($t in $Mounted) {
        New-Item -ItemType Directory -Path (Join-Path $Fake.Root $t) | Out-Null
        Set-Content -Path (Join-Path (Join-Path $Fake.Root $t) 'entry') -Value 'x'
    }
    foreach ($t in @($Mounted) + @($Unmounted)) {
        if ($t -and $NoService -notcontains $t) { $Fake.Services[$t] = 'Running' }
    }
    $spec = (@($Mounted) + @($Unmounted) | Where-Object { $_ } |
             ForEach-Object { "$_=$(Join-Path $Fake.Root $_)" + [IO.Path]::DirectorySeparatorChar }) -join ';'
    return $spec
}

# The script answers with [Console]::Out.Write (no host formatting, no line
# wrapping over WinRM), so its stdout is captured here, not its pipeline.
function Invoke-Captured([scriptblock]$Block) {
    $saved = [Console]::Out
    $buffer = New-Object IO.StringWriter
    [Console]::SetOut($buffer)
    try { & $Block | Out-Null } finally { [Console]::SetOut($saved) }
    return $buffer.ToString()
}

function Run-Heal([string]$Spec, [string[]]$Restart = @(), [int]$WaitS = 2) {
    $out = Invoke-Captured { & $Script -Spec $Spec -Restart $Restart -WaitS $WaitS -PollMs 50 }
    $views = @(ConvertFrom-Json -InputObject ($out -join ''))
    $byTag = @{}
    foreach ($v in $views) { $byTag[$v.tag] = $v }
    return $byTag
}

# --- a probe after a resume: the dead letter is seen, the Running service ignored ---------
$spec = New-Guest -Mounted 'Downloads', 'Games' -Unmounted 'Console'
$r = Run-Heal $spec
Check 'probe: a mounted share answers' $r['Games'].ok $true
Check 'probe: a vanished letter does not answer' $r['Console'].ok $false
Check 'probe: although its service says Running' $r['Console'].service 'Running'
Check 'probe: the error is reported verbatim' ([string]::IsNullOrEmpty($r['Console'].error)) $false
Check 'probe: nothing restarted' $Fake.Restarted.Count 0

# --- an EMPTY share is healthy: real I/O, not "has content" ---------------------------------
$spec = New-Guest -Mounted @() -Unmounted 'Downloads'
New-Item -ItemType Directory -Path (Join-Path $Fake.Root 'Downloads') | Out-Null
$r = Run-Heal $spec
Check 'probe: an empty mounted share answers' $r['Downloads'].ok $true

# --- repair: only the named service is restarted, and the letter is back -------------------
$spec = New-Guest -Mounted 'Downloads', 'Games' -Unmounted 'Console'
$r = Run-Heal $spec -Restart 'Console'
Check 'repair: only Console restarted' ($Fake.Restarted -join ',') 'Console'
Check 'repair: Console answers again' $r['Console'].ok $true
Check 'repair: Games untouched and still fine' $r['Games'].ok $true

# --- a restart that does not bring the letter back is reported, bounded in time -----------
$spec = New-Guest -Mounted 'Games' -Unmounted 'Console'
$Fake.NoMount = @('Console')
$t0 = Get-Date
$r = Run-Heal $spec -Restart 'Console' -WaitS 1
Check 'still dead: reported as not answering' $r['Console'].ok $false
Check 'still dead: the wait is bounded' (((Get-Date) - $t0).TotalSeconds -lt 10) $true

# --- a restart that throws is reported, and the other shares are still restarted -----------
$spec = New-Guest -Mounted @() -Unmounted 'Games', 'Console'
$Fake.Throws = @('Games')
$r = Run-Heal $spec -Restart 'Games', 'Console' -WaitS 1
Check 'throw: the error is carried' $r['Games'].restart_error 'Cannot start service NivuusShare_Games'
Check 'throw: the next share is still restarted' $r['Console'].ok $true

# --- no service: reported as such (null), never created ------------------------------------
$spec = New-Guest -Mounted @() -Unmounted 'ConsoleSave' -NoService 'ConsoleSave'
$r = Run-Heal $spec
Check 'no service: null status' ($null -eq $r['ConsoleSave'].service) $true

# --- the exact shape share_heal_guest.command() sends: a script block called inline ---------
$spec = New-Guest -Mounted 'Games' -Unmounted 'Console'
$body = Get-Content -Raw -Path $Script
$sb = [scriptblock]::Create("& {`n$body`n} -Spec '$spec' -Restart @('Console') -WaitS 2")
$out = Invoke-Captured $sb
$views = @(ConvertFrom-Json -InputObject ($out -join ''))
Check 'inline: one view per share' $views.Count 2
Check 'inline: Console restored' (@($views | Where-Object { $_.tag -eq 'Console' })[0].ok) $true

# --- a single share still comes back as JSON the host parses ---------------------------------
$spec = New-Guest -Mounted 'Games' -Unmounted @()
$out = Invoke-Captured { & $Script -Spec $spec }
Check 'single share: JSON object or array with the tag' (($out -join '') -match '"tag":"Games"') $true

if ($failures.Count) {
    $failures | ForEach-Object { Write-Host "FAIL $_" }
    exit 1
}
Write-Host 'test_share_heal: all checks passed'
exit 0
