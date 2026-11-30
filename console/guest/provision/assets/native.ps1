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
