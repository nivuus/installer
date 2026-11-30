<#
    Behaviour of Invoke-Python (provision/assets/native.ps1): the retro report
    reaches D:\state\retro.status intact, in any script.

    Run: pwsh -NoProfile -File console/tests/test_python_encoding.ps1
    (console/Makefile's test-guest-ps target runs it). Exit 0 when every
    check holds, 1 otherwise. Needs /bin/sh: the fake Python is a shell script.

    What it reproduces. On the guest provisioned 2026-11-30 the witness read
    U+00D3 for U+00E0 and U+2554 for U+00C9: Python 3.12 writes a pipe in the
    ANSI code page (cp1252) unless UTF-8 mode or PYTHONIOENCODING says
    otherwise, and Windows PowerShell 5.1 decodes native output with
    [Console]::OutputEncoding, the OEM code page (cp850). pwsh decodes native
    output the same way, so setting cp850 here reproduces the guest's reader;
    the fake Python below reproduces its writer, following CPython's rule
    (PYTHONIOENCODING first, then PYTHONUTF8, then the ANSI code page). The
    control check runs the same command through plain Invoke-Native and must
    see the corruption: if it does not, this test can no longer fail.

    ASCII only, like every guest script: non-ASCII text is built from code
    points.
#>
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Assets = Join-Path (Split-Path -Parent $Here) 'guest/provision/assets'
. (Join-Path $Assets 'native.ps1')
. (Join-Path $Assets 'retro-status.ps1')

$failures = New-Object System.Collections.ArrayList
function Check([string]$Label, $Got, $Want) {
    if ($Got -ne $Want) { [void]$failures.Add("${Label}: got '$Got', want '$Want'") }
}
function S([int[]]$CodePoints) { -join ($CodePoints | ForEach-Object { [char]::ConvertFromUtf32($_) }) }

$work = Join-Path ([System.IO.Path]::GetTempPath()) ("py-enc-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $work | Out-Null
try {
    # The report retro prints, in three scripts: French accents, Japanese,
    # Arabic (right to left). Built from code points, written as UTF-8 and,
    # for the Latin lines only, as cp1252 - CJK and Arabic have no cp1252
    # form, and CPython raises UnicodeEncodeError on them.
    $latin = @(
        ('  ' + (S 0xB7) + ' cemu : ' + (S 0xE0) + ' jour'),
        ('  ! vita3k : ' + (S 0xC9) + 'CHEC : Vita3K'))
    $other = @(
        ('  ' + (S 0xB7) + ' ' + (S 0x30F4,0x30A3,0x30FC,0x30BF) + ' : ok'),
        ('  ' + (S 0xB7) + ' ' + (S 0x0644,0x0639,0x0628,0x0629) + ' : ok'))
    $expected = $latin + $other
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText((Join-Path $work 'report.utf8'), (($expected -join "`n") + "`n"), $utf8)
    $cp1252 = [System.Text.Encoding]::GetEncoding(1252)
    [System.IO.File]::WriteAllText((Join-Path $work 'report.cp1252'), (($latin -join "`n") + "`n"), $cp1252)

    $python = Join-Path $work 'python'
    [System.IO.File]::WriteAllText($python, @'
#!/bin/sh
here=$(dirname "$0")
if [ -n "$PYTHONIOENCODING" ]; then enc=$PYTHONIOENCODING
elif [ "$PYTHONUTF8" = 1 ]; then enc=utf-8
else enc=cp1252; fi
case "$enc" in
  utf-8|utf8) cat "$here/report.utf8" ;;
  *) cat "$here/report.cp1252"
     echo "UnicodeEncodeError: 'charmap' codec can't encode characters" >&2
     exit 1 ;;
esac
'@.Replace("`r`n", "`n"))
    & chmod +x $python

    # The guest's reader: the OEM code page. Variables a caller may already
    # carry, to prove they are restored rather than cleared.
    [Console]::OutputEncoding = [System.Text.Encoding]::GetEncoding(850)
    $env:PYTHONUTF8 = $null
    $env:PYTHONIOENCODING = 'cp1252'

    # Control: the path stage 32 took on 2026-11-30.
    $control = @(Invoke-Native { & $python })
    Check 'control: plain Invoke-Native garbles U+00E0 into U+00D3' `
        (($control -join "`n").Contains((S 0xD3) + ' jour')) $true

    $out = @(Invoke-Python { & $python })
    Check 'retro exit code reaches the caller' $LASTEXITCODE 0
    Check 'the report is read line for line' ($out -join '|') ($expected -join '|')

    Check 'OutputEncoding restored for the next stages' ([Console]::OutputEncoding.CodePage) 850
    Check 'PYTHONIOENCODING restored, not cleared' $env:PYTHONIOENCODING 'cp1252'
    Check 'PYTHONUTF8 left unset as it was' ($null -eq $env:PYTHONUTF8) $true

    # The witness, as the host reads it (retro_sync_witness: bytes decoded as
    # strict UTF-8, header lines starting with '#', hence no BOM).
    $EmulationRoot = 'D:\Emulation'
    $RetroStatusFile = Join-Path $work 'retro.status'
    Write-RetroStatus 'partial' $out 'pkg'
    $bytes = [System.IO.File]::ReadAllBytes($RetroStatusFile)
    Check 'the witness starts with its header, no BOM' ([char]$bytes[0]) '#'
    $strict = New-Object System.Text.UTF8Encoding($false, $true)
    $text = $strict.GetString($bytes)
    $report = ($text -split "`r?`n")
    $at = [array]::IndexOf($report, 'report:')
    Check 'the witness carries the report verbatim' `
        (($report[($at + 1)..($at + $expected.Count)]) -join '|') ($expected -join '|')
}
finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}

if ($failures.Count) {
    "FAIL ($($failures.Count))"
    $failures | ForEach-Object { "  - $_" }
    exit 1
}
'OK - Invoke-Python keeps the retro report intact'
