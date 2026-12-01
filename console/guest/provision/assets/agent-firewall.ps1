<#
    The inbound UDP rule desk's agent needs to receive WebRTC traffic.

    Every window desk serves is its own WebRTC peer connection, opened by
    agent.exe on an ephemeral UDP port of the guest (192.168.3.2). A LAN
    browser normally announces its host candidate as an mDNS name the agent
    cannot resolve, so the connectivity checks have to come IN from the
    browser. With the Windows Firewall on, the network in the Public category
    and no rule naming agent.exe, they are dropped: ICE stays in "Checking",
    the client gives up, and since a window only wakes its capture when the
    client announces it is visible, the page stays black with no error
    anywhere. Observed on the guest rebuilt 2026-11-30 (provision B5): four
    sessions, `ICE state=Checking` then "the client disconnected", zero
    frames, with the firewall on, Public, and no agent rule. The drop and the
    mDNS candidate are inferred from that configuration (drop logging was
    off, candidates are not logged), not captured.

    Scope: UDP only (the agent's media and file bridge are UDP; its
    signalling is an outbound WebSocket), the program path stage 40 deploys,
    and remote addresses in 192.168.0.0/16 - the host's LAN and VM bridges,
    through which every browser on the LAN reaches the guest.

    Usage, after dot-sourcing this file:
        Set-AgentFirewallRule -Program 'C:\nivuus\agent\agent.exe'   # stage 40
        Assert-AgentFirewallRule -Program 'C:\nivuus\agent\agent.exe' # stage 99

    ASCII only: 5.1 reads a .ps1 without BOM in the ANSI code page.
#>

$AgentFirewallRuleName = 'nivuus-desk-agent-udp-in'
$AgentFirewallRemoteAddress = '192.168.0.0/16'
# How the address filter may read the scope back. The firewall stores a subnet
# and Get-NetFirewallAddressFilter is expected to return it in mask form, but
# that round trip has not been read on a guest yet: both spellings of the SAME
# subnet are accepted, anything else is refused.
$AgentFirewallRemoteAddressForms = @('192.168.0.0/16', '192.168.0.0/255.255.0.0')

function Set-AgentFirewallRule {
    param([Parameter(Mandatory = $true)][string]$Program)
    # Remove first: a rebuild re-runs this stage, and a rule left over with an
    # older scope would otherwise survive next to (or instead of) this one.
    Get-NetFirewallRule -Name $AgentFirewallRuleName -ErrorAction SilentlyContinue |
        Remove-NetFirewallRule
    New-NetFirewallRule -Name $AgentFirewallRuleName `
        -DisplayName 'desk agent (WebRTC, UDP in)' `
        -Direction Inbound -Action Allow -Protocol UDP -Profile Any `
        -Program $Program -RemoteAddress $AgentFirewallRemoteAddress | Out-Null
    Assert-AgentFirewallRule -Program $Program
    Write-Host "firewall rule $AgentFirewallRuleName allows inbound UDP to $Program from $AgentFirewallRemoteAddress"
}

function Assert-AgentFirewallRule {
    param([Parameter(Mandatory = $true)][string]$Program)
    $rule = Get-NetFirewallRule -Name $AgentFirewallRuleName -ErrorAction SilentlyContinue
    if (-not $rule) {
        throw "no firewall rule ${AgentFirewallRuleName}: inbound WebRTC to the desk agent is blocked and every desk window stays black"
    }
    # Enabled comes back as the string 'True'/'False' (an enum), not a bool.
    $problems = @()
    if ("$($rule.Enabled)" -ne 'True') { $problems += "Enabled=$($rule.Enabled)" }
    if ("$($rule.Direction)" -ne 'Inbound') { $problems += "Direction=$($rule.Direction)" }
    if ("$($rule.Action)" -ne 'Allow') { $problems += "Action=$($rule.Action)" }
    $app = $rule | Get-NetFirewallApplicationFilter
    if ("$($app.Program)" -ne $Program) { $problems += "Program=$($app.Program)" }
    $port = $rule | Get-NetFirewallPortFilter
    if ("$($port.Protocol)" -ne 'UDP') { $problems += "Protocol=$($port.Protocol)" }
    $addr = $rule | Get-NetFirewallAddressFilter
    if ($AgentFirewallRemoteAddressForms -notcontains "$($addr.RemoteAddress)") {
        $problems += "RemoteAddress=$($addr.RemoteAddress)"
    }
    if ($problems) {
        throw "firewall rule $AgentFirewallRuleName is not the one desk needs ($($problems -join ', ')): inbound WebRTC to the desk agent may be blocked"
    }
}
