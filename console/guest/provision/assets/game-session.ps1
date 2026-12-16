<#
    The command Apollo TRACKS for one game's entry (apollo_library.py).

    It launches nothing: steam-launch.ps1 -Mode Game, the entry's "detached"
    command, hands the game to Steam outside Apollo's process group, so a
    disconnect never kills the game. This script only watches it, because
    Apollo ends the Moonlight session when its tracked command returns:
    QUITTING THE GAME CLOSES THE STREAM, the behaviour chosen by the owner on
    2026-12-13. steam-session.ps1 plays the same role for Steam itself.

    Two ways to see a game, one per kind of Steam entry:
      -SteamAppId <id>  a Steam game. Steam itself keeps
                        HKCU\Software\Valve\Steam\Apps\<id>\Running at 1 while
                        it runs, through any launcher the game chains into;
                        Updating at 1 while it patches before starting.
      -MatchB64 <b64>   a non-Steam shortcut (the emulated games). Steam keeps
                        no Running flag for those; the process is found by its
                        command line, which carries the shortcut's launch
                        options - the ROM path for retro-launch.exe, which
                        waits for its emulator. UTF-16LE base64, so quotes and
                        any script in a ROM name survive the trip.

    A reconnection finds the game already running and starts watching at
    once. Returning early is never silent: the reason goes to the log.

    -Close is the entry's prep-cmd "undo". Apollo runs it when the app is
    TERMINATED - Quit in Moonlight, or another entry started - and never on a
    plain disconnect, which only runs the pause commands (Apollo 0.4.6,
    proc_t::terminate vs proc_t::pause). Without it, quitting ended the
    stream and left the game running behind the next one (2026-12-16: Spyro
    still playing under DiRT Showdown). It closes the game the way Apollo
    closes an app it launched itself: ask its windows to close, wait, then
    end what is left.

    -RunningSteamGame, with -Close only, is the "undo" of the Steam Big
    Picture entry (apps.json.j2). That entry does not know which game will be
    played in it, so the game to close is the one Steam reports running:
    HKCU\Software\Valve\Steam RunningAppID, 0 when none. Without it, Quit on
    that entry ended the stream and left the game running (2026-12-16: DiRT
    Showdown opened from Big Picture, still running after Quit).
#>
param([string]$SteamAppId = '', [string]$MatchB64 = '', [switch]$Close, [switch]$RunningSteamGame)

$ErrorActionPreference = 'Continue'
$Log = 'C:\nivuus\apollo\game-session.log'
# Steam may be starting cold, updating itself, then the game (242 MB for the
# client alone on 2026-08-26), then running the game's first-run installers.
# Past this with no game at all, the launch failed: end the session rather
# than leave the client in front of an empty screen.
$AppearDeadlineSeconds = 600
# A game that restarts itself (launcher -> game, settings applied) disappears
# for an instant; a game that was quit stays gone.
$GraceSeconds = 5
# How long a game asked to close gets before it is ended. Apollo's own
# exit-timeout for the apps it launches is 5 s; a game saving on exit needs more.
$CloseSeconds = 15

function Write-Log([string]$Message) {
    try { Add-Content -Path $Log -Value ("{0}  {1}" -f (Get-Date -Format 's'), $Message) } catch { }
}

if ($RunningSteamGame) {
    if (-not $Close) { Write-Log '-RunningSteamGame is only meaningful with -Close'; return }
    $running = [string](Get-ItemProperty -Path 'HKCU:\Software\Valve\Steam' -ErrorAction SilentlyContinue).RunningAppID
    if (-not $running -or $running -eq '0') { Write-Log 'close: no Steam game running'; return }
    $SteamAppId = $running
}
if ($SteamAppId -and $SteamAppId -notmatch '^\d+$') { Write-Log "invalid SteamAppId '$SteamAppId'"; return }
$match = ''
if ($MatchB64) {
    try { $match = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($MatchB64)) }
    catch { Write-Log "invalid MatchB64: $_"; return }
}
if (-not $SteamAppId -and -not $match) { Write-Log 'nothing to watch'; return }

function Get-AppKey {
    Get-ItemProperty -Path "HKCU:\Software\Valve\Steam\Apps\$SteamAppId" -ErrorAction SilentlyContinue
}

function Test-GameRunning {
    if ($SteamAppId) { return ((Get-AppKey).Running -eq 1) }
    $procs = Get-CimInstance Win32_Process -Property CommandLine -ErrorAction SilentlyContinue
    foreach ($p in $procs) {
        if ($p.CommandLine -and $p.CommandLine.Contains($match)) { return $true }
    }
    return $false
}

function Get-SteamGameDirs {
    # Every library folder Steam knows, then this app's install directory in
    # the one that holds its manifest.
    $steam = (Get-ItemProperty -Path 'HKCU:\Software\Valve\Steam' -ErrorAction SilentlyContinue).SteamPath
    if (-not $steam) { return @() }
    $libs = @($steam -replace '/', '\')
    $folders = Join-Path $steam 'steamapps\libraryfolders.vdf'
    if (Test-Path $folders) {
        foreach ($m in [regex]::Matches((Get-Content $folders -Raw), '"path"\s+"([^"]+)"')) {
            $libs += $m.Groups[1].Value -replace '\\\\', '\'
        }
    }
    foreach ($lib in ($libs | Select-Object -Unique)) {
        $acf = Join-Path $lib "steamapps\appmanifest_$SteamAppId.acf"
        if (-not (Test-Path $acf)) { continue }
        $dir = [regex]::Match((Get-Content $acf -Raw), '"installdir"\s+"([^"]+)"').Groups[1].Value
        if ($dir) { Join-Path $lib "steamapps\common\$dir\" }
    }
}

function Get-GameProcesses {
    $all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    if ($SteamAppId) {
        $dirs = @(Get-SteamGameDirs)
        return @($all | Where-Object {
            $path = $_.ExecutablePath
            $path -and ($dirs | Where-Object { $path.StartsWith($_, [StringComparison]::OrdinalIgnoreCase) })
        })
    }
    # A shortcut: the launcher carrying the ROM, and everything it started
    # (retro-launch.exe waits for its emulator).
    $found = @($all | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($match) })
    $ids = @($found | ForEach-Object { $_.ProcessId })
    do {
        $children = @($all | Where-Object { $ids -contains $_.ParentProcessId -and $ids -notcontains $_.ProcessId })
        $found += $children
        $ids += @($children | ForEach-Object { $_.ProcessId })
    } while ($children.Count)
    return $found
}

function Close-Game {
    $procs = @(Get-GameProcesses)
    if (-not $procs.Count) { Write-Log "close: $what is not running"; return }
    foreach ($p in $procs) {
        $proc = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
        if ($proc -and $proc.MainWindowHandle -ne [IntPtr]::Zero) {
            Write-Log "close: asking $($proc.ProcessName) ($($proc.Id)) to close: $($proc.CloseMainWindow())"
        }
    }
    $left = $procs
    $deadline = (Get-Date).AddSeconds($CloseSeconds)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        $left = @($procs | Where-Object { Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue })
        if (-not $left.Count) { Write-Log "close: $what closed"; return }
    }
    foreach ($p in $left) {
        Write-Log "close: $($p.Name) ($($p.ProcessId)) still running after $CloseSeconds s - ended"
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
}

function Test-GameUpdating {
    $SteamAppId -and ((Get-AppKey).Updating -eq 1)
}

$what = if ($SteamAppId) { "Steam app $SteamAppId" } else { "shortcut '$match'" }
if ($Close) { Close-Game; return }
Write-Log "--- watching $what"

$deadline = (Get-Date).AddSeconds($AppearDeadlineSeconds)
while (-not (Test-GameRunning)) {
    if (Test-GameUpdating) { $deadline = (Get-Date).AddSeconds($AppearDeadlineSeconds) }
    if ((Get-Date) -gt $deadline) {
        Write-Log "no game after $AppearDeadlineSeconds s - end of session"
        return
    }
    Start-Sleep -Seconds 2
}
Write-Log 'game running'

while ($true) {
    Start-Sleep -Seconds 2
    if (Test-GameRunning) { continue }
    $back = $false
    $graceEnd = (Get-Date).AddSeconds($GraceSeconds)
    while ((Get-Date) -lt $graceEnd) {
        Start-Sleep -Milliseconds 500
        if (Test-GameRunning) { $back = $true; break }
    }
    if (-not $back) { break }
}

# Returning closes the Moonlight session. That is the intended behaviour.
Write-Log 'game closed - end of the streaming session'
