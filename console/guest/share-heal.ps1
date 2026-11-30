# Read the virtio-fs shares, and restart the services of those named in
# -Restart. Sent INLINE over WinRM by share_heal_guest.py, never staged on a
# share (the share is what may be dead). The whole command must stay under
# cmd.exe's 8191-character line once UTF-16 and base64 encoded, so the why
# lives in share_heal.py, not here. Windows PowerShell 5.1, ASCII only.
param([string]$Spec, [string[]]$Restart = @(), [int]$WaitS = 30, [int]$PollMs = 1000)
$ErrorActionPreference = 'Stop'

# Real I/O on the volume root: one directory entry is asked of virtiofs.exe.
function Test-Share([string]$Path) {
    try {
        $e = [IO.Directory]::EnumerateFileSystemEntries($Path).GetEnumerator()
        [void]$e.MoveNext()
        $e.Dispose()
        return $null
    } catch {
        return $_.Exception.GetBaseException().Message
    }
}

function Read-Shares {
    foreach ($pair in ($Spec -split ';')) {
        $tag, $path = $pair -split '=', 2
        $svc = Get-Service -Name "NivuusShare_$tag" -ErrorAction SilentlyContinue
        $err = Test-Share $path
        [pscustomobject]@{
            tag = $tag; ok = ($null -eq $err); error = $err
            service = $(if ($svc) { [string]$svc.Status } else { $null })
            restart_error = $restartErrors[$tag]
        }
    }
}

$restartErrors = @{}
foreach ($tag in $Restart) {
    try {
        Restart-Service -Name "NivuusShare_$tag" -Force
    } catch {
        $restartErrors[$tag] = $_.Exception.GetBaseException().Message
    }
}

# A restarted service mounts asynchronously: wait, bounded, for those only.
$deadline = [DateTime]::UtcNow.AddSeconds($WaitS)
while ($true) {
    $view = @(Read-Shares)
    $pending = @($view | Where-Object { -not $_.ok -and $Restart -contains $_.tag })
    if ($pending.Count -eq 0 -or [DateTime]::UtcNow -ge $deadline) { break }
    Start-Sleep -Milliseconds $PollMs
}
[Console]::Out.Write((ConvertTo-Json -Compress -InputObject $view))
