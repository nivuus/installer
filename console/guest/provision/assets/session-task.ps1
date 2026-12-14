<#
    The action of a scheduled task that runs a PowerShell script in the
    interactive session WITHOUT opening a window there.

    Session 1 is the session Apollo streams. A window that opens in it, even
    for a fraction of a second, takes the foreground from the game being
    played - and a game in exclusive fullscreen answers by minimising: the
    stream shows the Windows desktop until the player clicks back.

    `powershell.exe -WindowStyle Hidden` DOES open one. powershell.exe is a
    console program, so Windows creates its console window when the process
    starts, before PowerShell has parsed a single argument; -WindowStyle
    Hidden only hides that window afterwards. Measured on the guest on
    2026-12-14: in one Spyro session the agent's restart (09:28:37, task
    guacamole-agent) and gaming-services-refresh (09:30:11) each put a
    powershell.exe window in session 1, and each was followed within a second
    by Steam switching to its desktop controller layout and the game
    rebuilding its display - two of the three "back to the desktop" the owner
    saw. Then, same day, two probe tasks run side by side and watched by the
    agent's window hook: the -WindowStyle Hidden one logged a powershell.exe
    window, the conhost --headless one logged none, and both scripts ran in
    session 1.

    `conhost.exe --headless` hosts the console with no window at all. The
    flag is not in Microsoft's public documentation; it is the console host's
    own argument (microsoft/terminal, ConsoleArguments.cpp) and has shipped
    with Windows since 1809. If a later build dropped it, the task would fail
    to start its script - loudly: stage 40 waits for the agent's session file
    and throws without it.

    Usage, after dot-sourcing this file:
        $action = New-SessionTaskAction -Script 'C:\nivuus\agent\run-agent.ps1'
        $action = New-SessionTaskAction -Script $s -Arguments '-Run'

    ASCII only: 5.1 reads a .ps1 without BOM in the ANSI code page.
#>

function New-SessionTaskAction {
    param([Parameter(Mandatory = $true)][string]$Script,
          [string]$Arguments = '')
    $argument = "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Script"
    if ($Arguments) { $argument = "$argument $Arguments" }
    New-ScheduledTaskAction -Execute 'conhost.exe' -Argument $argument
}
