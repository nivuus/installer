<#
    Read the Steam library as raw bytes, for apollo_library_sync.py.

    Sent over WinRM by the host, never installed on the guest. It parses
    nothing it does not have to: every appmanifest_*.acf and every user's
    shortcuts.vdf travel back as base64 of their bytes, and the host parses
    them with the `vdf` library. Windows PowerShell 5.1 reads a BOM-less
    UTF-8 file as ANSI, so letting it read the text would hand the host
    mojibake for any title outside ASCII.

    The one thing parsed here is libraryfolders.vdf, and only its "path"
    values, to find the other library folders: the host needs every
    appmanifest, and asking it for each folder would take a second round
    trip for one line of regex.

    Expects $SteamRoot, prepended by the caller. Writes ONE line on stdout:
    base64 of the UTF-8 JSON report.
#>
$ErrorActionPreference = 'Stop'

function ConvertTo-B64([byte[]]$Bytes) { [Convert]::ToBase64String($Bytes) }

$libraries = New-Object System.Collections.Generic.List[string]
$libraries.Add($SteamRoot)
$folders = Join-Path $SteamRoot 'steamapps\libraryfolders.vdf'
if (Test-Path -LiteralPath $folders) {
    $text = [IO.File]::ReadAllText($folders, [Text.Encoding]::UTF8)
    foreach ($m in [regex]::Matches($text, '"path"\s+"((?:[^"\\]|\\.)*)"')) {
        $path = $m.Groups[1].Value -replace '\\\\', '\'
        if (-not ($libraries -contains $path)) { $libraries.Add($path) }
    }
}

$manifests = @()
foreach ($lib in $libraries) {
    $dir = Join-Path $lib 'steamapps'
    if (-not (Test-Path -LiteralPath $dir)) { continue }
    foreach ($f in Get-ChildItem -LiteralPath $dir -Filter 'appmanifest_*.acf' -File) {
        $manifests += ConvertTo-B64 ([IO.File]::ReadAllBytes($f.FullName))
    }
}

$users = @()
$userdata = Join-Path $SteamRoot 'userdata'
if (Test-Path -LiteralPath $userdata) {
    foreach ($u in Get-ChildItem -LiteralPath $userdata -Directory) {
        $vdf = Join-Path $u.FullName 'config\shortcuts.vdf'
        if (-not (Test-Path -LiteralPath $vdf)) { continue }
        $grid = Join-Path $u.FullName 'config\grid'
        $names = @()
        if (Test-Path -LiteralPath $grid) {
            $names = @(Get-ChildItem -LiteralPath $grid -File | ForEach-Object Name)
        }
        $users += @{ id = $u.Name; grid_dir = $grid; grid = $names
                     shortcuts = ConvertTo-B64 ([IO.File]::ReadAllBytes($vdf)) }
    }
}

$report = @{ libraries = @($libraries); manifests = @($manifests); users = @($users) }
$json = ConvertTo-Json -InputObject $report -Depth 5 -Compress
[Console]::Out.Write((ConvertTo-B64 ([Text.Encoding]::UTF8.GetBytes($json))))
