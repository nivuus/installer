<#
    console/guest/provision/assets/smartmontools.ps1 against a fake installer.

    Run: pwsh -NoProfile -File console/tests/test_smartmontools.ps1
    (console/Makefile's test-guest-ps target runs it in a pwsh container).
    Exit 0 when every check holds, 1 otherwise.

    Start-Process and Get-ItemProperty are replaced by functions (they win
    over the cmdlets). The fake installer "installs" by writing an
    executable smartctl.exe that prints a version line, and by adding the
    bin directory to a fake machine Path.
#>
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Script = Join-Path (Split-Path -Parent $Here) 'guest/provision/assets/smartmontools.ps1'

$failures = New-Object System.Collections.ArrayList
function Check([string]$Label, $Got, $Want) {
    if ($Got -ne $Want) { [void]$failures.Add("${Label}: got '$Got', want '$Want'") }
}

$Fake = @{ Path = ''; Writes = '7.5'; AddPath = $true; Exit = 0; Hang = $false
           Runs = New-Object System.Collections.ArrayList }

function Write-FakeSmartctl([string]$Dir, [string]$Version) {
    New-Item -ItemType Directory -Force -Path (Join-Path $Dir 'bin') | Out-Null
    $exe = Join-Path $Dir 'bin/smartctl.exe'
    Set-Content -Path $exe -Value "#!/bin/sh`necho 'smartctl $Version 2025-04-30 r5714 [x86_64-w64-mingw32-w11-b26100] (sf-$Version-1)'`necho 'Copyright (C) 2002-25, Bruce Allen, Christian Franke'"
    chmod +x $exe
}

function Start-Process {
    param($FilePath, [switch]$PassThru, $WindowStyle, $ArgumentList)
    [void]$Fake.Runs.Add(($ArgumentList -join ' '))
    $dir = (@($ArgumentList) | Where-Object { $_ -like '/D=*' } | Select-Object -First 1).Substring(3)
    if (-not $Fake.Hang) {
        if ($Fake.Writes) { Write-FakeSmartctl $dir $Fake.Writes }
        if ($Fake.AddPath) { $Fake.Path = "$($Fake.Path);$(Join-Path $dir 'bin')" }
    }
    $p = [pscustomobject]@{ ExitCode = $Fake.Exit; Hang = $Fake.Hang; Killed = $false }
    $p | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value { param($ms) -not $this.Hang }
    $p | Add-Member -MemberType ScriptMethod -Name Kill -Value { $this.Killed = $true }
    return $p
}

function Get-ItemProperty { param($Path, $Name) [pscustomobject]@{ Path = $Fake.Path } }

function New-Case {
    $root = Join-Path ([IO.Path]::GetTempPath()) ("smart-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Path $root | Out-Null
    $installer = Join-Path $root 'smartmontools-7.5.win32-setup.exe'
    Set-Content -Path $installer -Value 'the pinned installer' -NoNewline
    $Fake.Path = 'C:\Windows\system32'; $Fake.Writes = '7.5'; $Fake.AddPath = $true
    $Fake.Exit = 0; $Fake.Hang = $false; $Fake.Runs.Clear()
    return @{ Root = $root; Installer = $installer; Dir = (Join-Path $root 'smartmontools')
              Sha = (Get-FileHash -Algorithm SHA256 -Path $installer).Hash.ToLowerInvariant() }
}

function Run-Asset($Case, [string]$Sha = $null, [string]$Version = '7.5') {
    $out = @(& $Script -Installer $Case.Installer -Version $Version -Sha256 $Sha `
                       -InstallDir $Case.Dir -TimeoutS 1)
    return @{ Code = $LASTEXITCODE; Last = $out[-1]; Out = ($out -join "`n") }
}

# --- absent: installed silently, the right components, on the Path ------------------------
$c = New-Case
$r = Run-Asset $c $c.Sha
Check 'absent: exit' $r.Code 0
Check 'absent: result' ($r.Last -like 'RESULT installed *') $true
Check 'absent: one installer run' $Fake.Runs.Count 1
Check 'absent: silent, exact components, fixed dir' $Fake.Runs[0] "/S /SO x64,smartctl,drivedb,uninst,path /D=$($c.Dir)"

# --- second pass: already, no installer run -----------------------------------------------
$Fake.Runs.Clear()
$r = Run-Asset $c $c.Sha
Check 'already: exit' $r.Code 10
Check 'already: installer not run' $Fake.Runs.Count 0

# --- an older version is replaced ---------------------------------------------------------
$c = New-Case
Write-FakeSmartctl $c.Dir '7.4'
$Fake.Path = "C:\Windows;$(Join-Path $c.Dir 'bin')"
$r = Run-Asset $c $c.Sha
Check 'older: exit' $r.Code 0
Check 'older: installer run' $Fake.Runs.Count 1

# --- installed but not on the machine Path: not "already" ---------------------------------
$c = New-Case
Write-FakeSmartctl $c.Dir '7.5'
$r = Run-Asset $c $c.Sha
Check 'off Path: reinstalled' $Fake.Runs.Count 1
Check 'off Path: exit' $r.Code 0

# --- wrong digest: refused, nothing run ---------------------------------------------------
$c = New-Case
$r = Run-Asset $c ('0' * 64)
Check 'digest: exit' $r.Code 30
Check 'digest: nothing run' $Fake.Runs.Count 0
Check 'digest: named' ($r.Last -like 'RESULT refused *sha256*') $true

# --- missing installer: refused -----------------------------------------------------------
$c = New-Case
Remove-Item $c.Installer
$r = Run-Asset $c
Check 'missing: exit' $r.Code 30

# --- installer error, wrong version, no Path, hang: failed --------------------------------
$c = New-Case; $Fake.Exit = 2
$r = Run-Asset $c
Check 'exit 2: failed' $r.Code 50
Check 'exit 2: named' ($r.Last -like 'RESULT failed *exited 2*') $true
$c = New-Case; $Fake.Writes = '7.4'
$r = Run-Asset $c
Check 'wrong version after install: failed' $r.Code 50
$c = New-Case; $Fake.AddPath = $false
$r = Run-Asset $c
Check 'not on Path after install: failed' $r.Code 50
Check 'not on Path: named' ($r.Last -like '*not on the machine Path*') $true
$c = New-Case; $Fake.Hang = $true
$r = Run-Asset $c
Check 'hang: failed' $r.Code 50
Check 'hang: named' ($r.Last -like '*did not finish*') $true

if ($failures.Count -gt 0) {
    Write-Output 'FAIL'
    $failures | ForEach-Object { Write-Output "  $_" }
    exit 1
}
Write-Output 'OK'
exit 0
