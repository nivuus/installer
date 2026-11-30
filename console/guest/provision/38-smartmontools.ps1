<#
    Stage 38: smartmontools, for the SMART log of the passed-through NVMe.

    The disk this guest boots from is the console's NVMe, passed through and
    bound to vfio-pci on the host for its whole life: the host cannot read
    its health, only this guest can. The host's MQTT agent asks
    `smartctl -j -a /dev/sda` over WinRM; this stage makes that answer.

    The install itself is assets\smartmontools.ps1, the same script the host
    stages over the Console share for guests provisioned before this stage
    existed (console/guest/smartmontools_sync.py). The version is read from
    the installer's own file name, which pinned_installers.py fixes.

    This stage NEVER fails provisioning: a monitoring tool missing is not a
    console that cannot play, and the host's nivuus-guest-smartmontools timer
    retries the very same install, and says so in the journal, until it
    holds. Same arbitration as stage 34. It does not stay silent either: the
    outcome is printed, and a failure is a warning in provision.log.
#>
param([Parameter(Mandatory = $true)][string]$PayloadRoot)

$ErrorActionPreference = 'Stop'
$dir = Join-Path $PayloadRoot 'drivers\smartmontools'
$asset = Join-Path $PayloadRoot 'provision\assets\smartmontools.ps1'

$installer = @(Get-ChildItem -Path $dir -Filter 'smartmontools-*.win32-setup.exe' -ErrorAction SilentlyContinue) |
    Select-Object -First 1
if (-not $installer) {
    Write-Warning "no smartmontools installer in $dir; the host's nivuus-guest-smartmontools timer installs it later"
    return
}
if ($installer.Name -notmatch '^smartmontools-(.+)\.win32-setup\.exe$') {
    Write-Warning "cannot read a version from $($installer.Name); smartmontools not installed by this stage"
    return
}
$version = $Matches[1]

$output = & $asset -Installer $installer.FullName -Version $version
$code = $LASTEXITCODE
foreach ($line in @($output)) { Write-Host $line }
if ($code -ne 0 -and $code -ne 10) {
    Write-Warning "smartmontools $version not installed (exit $code); the host's nivuus-guest-smartmontools timer retries it"
}
