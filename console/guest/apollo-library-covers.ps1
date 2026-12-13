<#
    Write the PNG covers the Apollo entries point at, for apollo_library_sync.py.

    Sent over WinRM by the host, never installed on the guest. Apollo accepts
    only a .png image-path and checks the extension alone, so a JPEG renamed
    .png would pass its check and then depend on what the client decodes:
    every cover is RE-ENCODED to PNG here, with System.Drawing, which ships
    with .NET Framework on every Windows - no Pillow on the guest.

    A COVER IS WRITTEN ONCE. Apollo derives the Moonlight id of an app from
    its name AND the bytes of its cover, and a client pins its shortcuts by
    that id: rewriting a cover for nothing would orphan them. A cover from a
    URL is therefore kept as long as it exists. A cover from a local file
    (the portrait grid image `retro sync` drops in Steam's grid folder) is
    re-made only when that file is newer than the cover: the owner chose a
    new image, and then the id moving is the expected consequence.

    An emulated game's job also carries `badge`, a base64 PNG (the console's
    colour logo, apollo_library_badges.py): it is drawn in the bottom-left
    corner on an opaque dark rounded plate. The badge's digest is part of `dest` (apollo_library.py),
    so a cover with a new badge is a NEW file; the variant it supersedes - same
    game key, other name - is removed. A game merely absent from this pass
    keeps its cover: only a superseded variant of a game still listed goes.
    Change the drawing below and BADGE_STYLE in apollo_library_badges.py moves
    with it.

    Expects $JobsB64, prepended by the caller: base64 of UTF-8 JSON, a list
    of {dest, url|file, badge?}. Writes ONE line on stdout: base64 of the
    UTF-8 JSON map dest -> "made" | "kept" | "removed" | "error: <why>".
#>
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$jobs = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($JobsB64)) | ConvertFrom-Json
$result = @{}

function Add-Badge($G, [int]$W, [int]$H, [string]$BadgeB64) {
    $stream = New-Object IO.MemoryStream (, [Convert]::FromBase64String($BadgeB64))
    $logo = [System.Drawing.Image]::FromStream($stream)
    $brush = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(255, 14, 14, 18))
    $plate = New-Object System.Drawing.Drawing2D.GraphicsPath
    try {
        # A wordmark: as tall as 6.5 % of the cover, never wider than half of it.
        $scale = [Math]::Min(($H * 0.065) / $logo.Height, ($W * 0.5) / $logo.Width)
        $lw = $logo.Width * $scale; $lh = $logo.Height * $scale
        $pad = $lh * 0.45
        $pw = $lw + 2 * $pad; $ph = $lh + 2 * $pad
        $margin = [Math]::Min($W, $H) * 0.035
        $x = $margin; $y = $H - $margin - $ph; $d = $ph * 0.5
        $plate.AddArc($x, $y, $d, $d, 180, 90)
        $plate.AddArc($x + $pw - $d, $y, $d, $d, 270, 90)
        $plate.AddArc($x + $pw - $d, $y + $ph - $d, $d, $d, 0, 90)
        $plate.AddArc($x, $y + $ph - $d, $d, $d, 90, 90)
        $plate.CloseFigure()
        $G.FillPath($brush, $plate)
        $G.DrawImage($logo, [single]($x + $pad), [single]($y + $pad), [single]$lw, [single]$lh)
    } finally { $plate.Dispose(); $brush.Dispose(); $logo.Dispose(); $stream.Dispose() }
}

function Save-AsPng([string]$Source, [string]$Dest, [string]$BadgeB64) {
    $tmp = "$Dest.tmp"
    $img = [System.Drawing.Image]::FromFile($Source)
    try {
        if (-not $BadgeB64) {
            $img.Save($tmp, [System.Drawing.Imaging.ImageFormat]::Png)
        } else {
            $canvas = New-Object System.Drawing.Bitmap $img.Width, $img.Height
            try {
                $g = [System.Drawing.Graphics]::FromImage($canvas)
                try {
                    $g.SmoothingMode = 'AntiAlias'
                    $g.InterpolationMode = 'HighQualityBicubic'
                    $g.PixelOffsetMode = 'HighQuality'
                    $g.DrawImage($img, 0, 0, $img.Width, $img.Height)
                    Add-Badge $g $img.Width $img.Height $BadgeB64
                } finally { $g.Dispose() }
                $canvas.Save($tmp, [System.Drawing.Imaging.ImageFormat]::Png)
            } finally { $canvas.Dispose() }
        }
    } finally { $img.Dispose() }
    Move-Item -LiteralPath $tmp -Destination $Dest -Force
}

# "shortcut-123.saturn-ab12cd34.png" -> "shortcut-123": the game a file is for.
function Get-GameKey([string]$Path) { ([IO.Path]::GetFileName($Path) -split '\.', 2)[0] }

foreach ($job in @($jobs)) {
    $dest = [string]$job.dest
    try {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        $have = Get-Item -LiteralPath $dest -ErrorAction SilentlyContinue
        if ($job.url) {
            if ($have) { $result[$dest] = 'kept'; continue }
            $download = [IO.Path]::GetTempFileName()
            try {
                Invoke-WebRequest -UseBasicParsing -Uri $job.url -OutFile $download -TimeoutSec 30
                Save-AsPng $download $dest ([string]$job.badge)
            } finally { Remove-Item -LiteralPath $download -Force -ErrorAction SilentlyContinue }
        } else {
            $src = Get-Item -LiteralPath ([string]$job.file)
            if ($have -and $have.LastWriteTimeUtc -ge $src.LastWriteTimeUtc) {
                $result[$dest] = 'kept'; continue
            }
            Save-AsPng $src.FullName $dest ([string]$job.badge)
        }
        $result[$dest] = 'made'
    } catch {
        $result[$dest] = "error: $($_.Exception.Message)"
    }
}

$dests = @{}; $keys = @{}
foreach ($job in @($jobs)) { $dests[[string]$job.dest] = 1; $keys[(Get-GameKey ([string]$job.dest))] = 1 }
foreach ($dir in @($jobs | ForEach-Object { Split-Path -Parent ([string]$_.dest) } | Sort-Object -Unique)) {
    Get-ChildItem -LiteralPath $dir -Filter '*.png' -File -ErrorAction SilentlyContinue | ForEach-Object {
        if (-not $dests.ContainsKey($_.FullName) -and $keys.ContainsKey((Get-GameKey $_.FullName))) {
            Remove-Item -LiteralPath $_.FullName -Force
            $result[$_.FullName] = 'removed'
        }
    }
}

$json = ConvertTo-Json -InputObject $result -Compress
[Console]::Out.Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))
