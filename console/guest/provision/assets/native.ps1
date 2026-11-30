<#
    Invoke-Native: run a native command from a script that runs under
    $ErrorActionPreference = 'Stop', without its stderr killing the script.

    Windows PowerShell 5.1 wraps every line a native command writes to stderr
    in an ErrorRecord once stderr is redirected (2>&1, 2>$null, *>&1), and
    under 'Stop' the first such record is a TERMINATING error - even with
    2>&1, even when the command succeeds. Measured on the guest
    (5.1.26100.1591, 2026-11-30): `& cmd /c "echo warn 1>&2" 2>&1 | % {}`
    terminates; the same call inside a block that sets 'Continue' does not,
    and $LASTEXITCODE still reaches the caller. Stage 32 died on exactly
    this: pip's "not on PATH" warning, after a SUCCESSFUL install.
    PowerShell 7 does not behave this way, so no test under pwsh can
    reproduce it; console/tests/test_native_stderr.ps1 guards it statically
    instead: a stderr redirection is allowed only where a 'Continue' set in
    the same block dominates it, which this function is the shared form of.

    Usage, after dot-sourcing this file:
        $out = @(Invoke-Native { & $exe --version })
        if ($LASTEXITCODE -ne 0) { throw "... $($out -join ' ')" }
    Returns stdout and stderr merged, as strings. The success verdict is the
    caller's, from $LASTEXITCODE (global, so it survives the scope).

    ASCII only: 5.1 reads a .ps1 without BOM in the ANSI code page.
#>

function Invoke-Native {
    param([Parameter(Mandatory = $true)][scriptblock]$Command)
    $ErrorActionPreference = 'Continue'
    & $Command 2>&1 | ForEach-Object { "$_" }
}

<#
    Invoke-Python: Invoke-Native for a Python program (python.exe, pip, or a
    console script such as retro.exe), with its text kept intact.

    Two encodings meet on that pipe, and both were wrong on the guest
    provisioned 2026-11-30, where every accented letter of the retro report
    in D:\state\retro.status came out as another character (U+00E0 as
    U+00D3, U+00C9 as U+2554, U+00B7 as U+00C0). Python 3.12 writes to a pipe
    in the ANSI code page (cp1252), and Windows PowerShell 5.1 decodes a
    native command's output with [Console]::OutputEncoding, the OEM code
    page (cp850): cp1252 byte 0xE0 is U+00E0, cp850 byte 0xE0 is U+00D3. A
    cp1252 child also cannot write a CJK or Arabic title at all.

    So both ends are set, together, for this call only: PYTHONUTF8 (PEP 540)
    and PYTHONIOENCODING (which overrides UTF-8 mode for stdio when set) make
    the child write UTF-8, and [Console]::OutputEncoding makes PowerShell
    decode UTF-8. One without the other still garbles the text. The host side
    already does the same over WinRM (retro_sync_guest.py, execute). Both
    are restored afterwards: the stages that follow run in this same process,
    and their native tools write the OEM code page.
#>
function Invoke-Python {
    param([Parameter(Mandatory = $true)][scriptblock]$Command)
    $savedEncoding = [Console]::OutputEncoding
    $savedUtf8 = $env:PYTHONUTF8
    $savedIo = $env:PYTHONIOENCODING
    try {
        [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
        $env:PYTHONUTF8 = '1'
        $env:PYTHONIOENCODING = 'utf-8'
        Invoke-Native $Command
    }
    finally {
        [Console]::OutputEncoding = $savedEncoding
        $env:PYTHONUTF8 = $savedUtf8
        $env:PYTHONIOENCODING = $savedIo
    }
}
