<#
    console/guest/provision/assets/agent-firewall.ps1 against a fake firewall,
    plus the wiring of that asset into stages 40 and 99.

    Run: pwsh -NoProfile -File console/tests/test_agent_firewall.ps1
    (console/Makefile's test-guest-ps target runs it).
    Exit 0 when every check holds, 1 otherwise.

    The NetSecurity cmdlets are replaced by functions (they win over the
    cmdlets, and do not exist at all under pwsh on Linux). A rule is a hash in
    $Fake.Rules keyed by its Name; its filters are read back from it.
#>
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Guest = Join-Path (Split-Path -Parent $Here) 'guest'
$Asset = Join-Path $Guest 'provision/assets/agent-firewall.ps1'
$Program = 'C:\nivuus\agent\agent.exe'

$failures = New-Object System.Collections.ArrayList
function Check([string]$Label, $Got, $Want) {
    if ($Got -ne $Want) { [void]$failures.Add("${Label}: got '$Got', want '$Want'") }
}

$Fake = @{ Rules = @{}; Created = 0; Removed = 0 }

function Get-NetFirewallRule {
    param($Name, $ErrorAction)
    if ($Fake.Rules.ContainsKey($Name)) { return [pscustomobject]$Fake.Rules[$Name] }
    if ($ErrorAction -ne 'SilentlyContinue') { throw "No MSFT_NetFirewallRule objects found with property 'Name' equal to '$Name'" }
}
function Remove-NetFirewallRule {
    param([Parameter(ValueFromPipeline = $true)]$InputObject)
    process { [void]$Fake.Rules.Remove($InputObject.Name); $Fake.Removed++ }
}
function New-NetFirewallRule {
    param($Name, $DisplayName, $Direction, $Action, $Protocol, $Profile, $Program, $RemoteAddress)
    if ($Fake.Rules.ContainsKey($Name)) { throw "duplicate rule $Name" }
    $Fake.Rules[$Name] = @{ Name = $Name; Enabled = 'True'; Direction = $Direction; Action = $Action
                            Program = $Program; Protocol = $Protocol; RemoteAddress = $RemoteAddress }
    $Fake.Created++
    [pscustomobject]$Fake.Rules[$Name]
}
function Get-NetFirewallApplicationFilter {
    param([Parameter(ValueFromPipeline = $true)]$InputObject)
    process { [pscustomobject]@{ Program = $InputObject.Program } }
}
function Get-NetFirewallPortFilter {
    param([Parameter(ValueFromPipeline = $true)]$InputObject)
    process { [pscustomobject]@{ Protocol = $InputObject.Protocol } }
}
function Get-NetFirewallAddressFilter {
    param([Parameter(ValueFromPipeline = $true)]$InputObject)
    process { [pscustomobject]@{ RemoteAddress = $InputObject.RemoteAddress } }
}

function Throws([scriptblock]$Block) {
    try { & $Block | Out-Null; return '' } catch { return "$_" }
}

. $Asset

# --- absent: Set creates exactly the rule desk needs ------------------------------------
$Fake.Rules.Clear(); $Fake.Created = 0; $Fake.Removed = 0
Set-AgentFirewallRule -Program $Program | Out-Null
$r = $Fake.Rules[$AgentFirewallRuleName]
Check 'set: one rule created' $Fake.Created 1
Check 'set: name' $r.Name 'nivuus-desk-agent-udp-in'
Check 'set: inbound' $r.Direction 'Inbound'
Check 'set: allow' $r.Action 'Allow'
Check 'set: UDP' $r.Protocol 'UDP'
Check 'set: program' $r.Program $Program
Check 'set: remote scope' $r.RemoteAddress '192.168.0.0/16'
Check 'assert after set: passes' (Throws { Assert-AgentFirewallRule -Program $Program }) ''

# --- the scope read back in mask form is the same subnet -----------------------------
$Fake.Rules[$AgentFirewallRuleName].RemoteAddress = '192.168.0.0/255.255.0.0'
Check 'assert: mask form of the same scope passes' (Throws { Assert-AgentFirewallRule -Program $Program }) ''
$Fake.Rules[$AgentFirewallRuleName].RemoteAddress = '192.168.0.0/255.255.255.0'
Check 'assert: a narrower mask is refused' `
    ((Throws { Assert-AgentFirewallRule -Program $Program }) -like '*RemoteAddress=192.168.0.0/255.255.255.0*') $true

# --- rebuild: Set replaces an older rule instead of stacking a duplicate ----------------
$Fake.Rules[$AgentFirewallRuleName].RemoteAddress = 'Any'
$Fake.Created = 0; $Fake.Removed = 0
Set-AgentFirewallRule -Program $Program | Out-Null
Check 'rebuild: old rule removed' $Fake.Removed 1
Check 'rebuild: one rule created' $Fake.Created 1
Check 'rebuild: scope restored' $Fake.Rules[$AgentFirewallRuleName].RemoteAddress '192.168.0.0/16'

# --- Assert refuses every way the rule can be wrong -------------------------------------
$Fake.Rules.Clear()
Check 'assert absent: throws, names the rule' `
    ((Throws { Assert-AgentFirewallRule -Program $Program }) -like '*no firewall rule nivuus-desk-agent-udp-in*') $true
$cases = @(
    @{ Field = 'Enabled'; Value = 'False' },
    @{ Field = 'Direction'; Value = 'Outbound' },
    @{ Field = 'Action'; Value = 'Block' },
    @{ Field = 'Program'; Value = 'C:\elsewhere\agent.exe' },
    @{ Field = 'Protocol'; Value = 'TCP' },
    @{ Field = 'RemoteAddress'; Value = 'LocalSubnet' }
)
foreach ($c in $cases) {
    $Fake.Rules.Clear()
    Set-AgentFirewallRule -Program $Program | Out-Null
    $Fake.Rules[$AgentFirewallRuleName][$c.Field] = $c.Value
    $msg = Throws { Assert-AgentFirewallRule -Program $Program }
    Check "assert wrong $($c.Field): throws and names it" ($msg -like "*$($c.Field)=$($c.Value)*") $true
}

# --- wiring: stage 40 creates it from the deployed path, stage 99 re-verifies it ---------
function Code([string]$Path) {
    $t = Get-Content -Raw -Path $Path
    $t = [regex]::Replace($t, '(?s)<#.*?#>', '')
    ($t -split "`n" | Where-Object { $_ -notmatch '^\s*#' }) -join "`n"
}
$s40 = Code (Join-Path $Guest 'provision/40-agent.ps1')
$s99 = Code (Join-Path $Guest 'provision/99-marker.ps1')
$dot = "provision\assets\agent-firewall.ps1"
Check '40 dot-sources the asset' $s40.Contains($dot) $true
Check '40 sets the rule on the deployed binary' $s40.Contains('Set-AgentFirewallRule -Program $agentExe') $true
Check '40 sets it only after the sha256 check' `
    ($s40.IndexOf('Set-AgentFirewallRule') -gt $s40.IndexOf('$agentHash -ne $agentConfig.Sha256')) $true
Check '40 sets it before the task starts' `
    ($s40.IndexOf('Set-AgentFirewallRule') -lt $s40.IndexOf('Start-ScheduledTask')) $true
Check '99 dot-sources the asset' $s99.Contains($dot) $true
Check '99 asserts the rule on the same path' $s99.Contains("Assert-AgentFirewallRule -Program '$Program'") $true
Check '99 asserts only when an agent is expected' `
    ($s99.IndexOf('Assert-AgentFirewallRule') -gt $s99.IndexOf('if ($agentExpected)') -and
     $s99.IndexOf('Assert-AgentFirewallRule') -lt $s99.IndexOf('desk agent not expected')) $true
Check '99 asserts before the marker is written' `
    ($s99.IndexOf('Assert-AgentFirewallRule') -lt $s99.IndexOf('PROVISION.done')) $true

if ($failures.Count) {
    $failures | ForEach-Object { Write-Host "FAIL $_" }
    exit 1
}
Write-Host 'test_agent_firewall: all checks passed'
exit 0
