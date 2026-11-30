<#
    Install the pinned smartmontools, once, idempotently.

    The console's NVMe is passed through to this guest and stays bound to
    vfio-pci on the host: smartctl here is the only reader of its SMART log.
    The host's MQTT agent runs `smartctl -j -a /dev/sda` over WinRM, through
    cmd.exe, so smartctl must be on the MACHINE Path, not merely installed.
    `/dev/sda` is \\.\PhysicalDrive0, which smartctl reaches behind
    stornvme.sys (smartctl(8), WINDOWS section; the guest's disk 0 is the
    passed-through NVMe, measured 2026-11-30).

    ONE script for both paths, so they cannot drift:
      * provision/38-smartmontools.ps1 runs it from the payload, offline;
      * console/guest/smartmontools_sync.py (host) stages it on the Console
        share with the installer and runs it over WinRM, which is how a guest
        provisioned before stage 38 existed gets smartctl.

    The installer is the official NSIS one. Its command line, from its own
    source (os_win32/installer.nsi, RELEASE_7_5):
      /S                  silent
      /SO x64,smartctl,drivedb,uninst,path
                          exactly these components: 64-bit binaries,
                          smartctl, its drive database, the uninstaller
                          (Programs and Features), and the install dir on
                          the machine Path. No smartd service, no menu.
      /D=<dir>            install directory; NSIS requires it LAST, unquoted.

    Exit codes (the host maps them):
      0 installed   10 already installed at -Version and on the Path
      30 refused (installer missing or not the pinned digest)
      50 failed (installer error or timeout, or the result does not check out)
    The last line of output is always "RESULT <word> <detail>".

    Windows PowerShell 5.1 syntax only.
#>
param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$Sha256,
    [string]$InstallDir = (Join-Path $env:ProgramFiles 'smartmontools'),
    [int]$TimeoutS = 300
)

$ErrorActionPreference = 'Stop'
$Bin = Join-Path $InstallDir 'bin'
$Smartctl = Join-Path $Bin 'smartctl.exe'
$EnvKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment'

function Finish([int]$Code, [string]$Word, [string]$Detail) {
    Write-Output "RESULT $Word $Detail"
    exit $Code
}

# "smartctl 7.5 2025-04-30 r5714 [x86_64-w64-mingw32-...] (sf-7.5-1)":
# the second word of the first line. $null when absent, '' when unreadable.
function Get-InstalledVersion {
    if (-not (Test-Path -LiteralPath $Smartctl)) { return $null }
    # Standalone script (the host stages it alone), so no native.ps1: the
    # same 'Continue' scope, inline. See native.ps1 for why it is needed.
    $first = @(& { $ErrorActionPreference = 'Continue'; & $Smartctl --version 2>$null }) |
        Select-Object -First 1
    if ("$first" -match '^smartctl (\S+) ') { return $Matches[1] }
    return ''
}

# The machine Path as the registry holds it: what a NEW process (the next
# WinRM shell) inherits, unlike this process's own $env:Path.
function Test-OnMachinePath {
    $path = (Get-ItemProperty -Path $EnvKey -Name Path).Path
    $hits = @("$path" -split ';' | Where-Object { $_.TrimEnd('\') -ieq $Bin.TrimEnd('\') })
    return $hits.Count -gt 0
}

try {
    $have = Get-InstalledVersion
    if ($have -eq $Version -and (Test-OnMachinePath)) {
        Finish 10 'already' "smartctl $Version is installed in $Bin and on the machine Path"
    }
    if (-not (Test-Path -LiteralPath $Installer)) {
        Finish 30 'refused' "no installer at $Installer"
    }
    if ($Sha256) {
        $got = (Get-FileHash -Algorithm SHA256 -LiteralPath $Installer).Hash.ToLowerInvariant()
        if ($got -ne $Sha256.ToLowerInvariant()) {
            Finish 30 'refused' "$Installer has sha256 $got, the pin says $Sha256; nothing was installed"
        }
    }
    $was = if ($null -eq $have) { 'absent' } else { "'$have'" }
    Write-Output "step: smartctl was $was; installing $Version from $Installer"

    $proc = Start-Process -FilePath $Installer -PassThru -WindowStyle Hidden `
        -ArgumentList @('/S', '/SO x64,smartctl,drivedb,uninst,path', "/D=$InstallDir")
    if (-not $proc.WaitForExit($TimeoutS * 1000)) {
        try { $proc.Kill() } catch { }
        Finish 50 'failed' "the installer did not finish within $TimeoutS s and was stopped"
    }
    if ($proc.ExitCode -ne 0) {
        Finish 50 'failed' "the installer exited $($proc.ExitCode)"
    }
    $now = Get-InstalledVersion
    if ($now -ne $Version) {
        Finish 50 'failed' "the installer succeeded but $Smartctl reports version '$now', not $Version"
    }
    if (-not (Test-OnMachinePath)) {
        Finish 50 'failed' "smartctl $Version is installed but $Bin is not on the machine Path: the MQTT agent's 'smartctl' would not resolve"
    }
    Finish 0 'installed' "smartctl $Version in $Bin, on the machine Path"
}
catch {
    Finish 50 'failed' $_.Exception.Message
}
