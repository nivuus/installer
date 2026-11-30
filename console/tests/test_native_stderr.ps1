<#
    Static guard: no native stderr redirection may run under 'Stop' in the
    guest scripts.

    Run: pwsh -NoProfile -File console/tests/test_native_stderr.ps1
    (console/Makefile's test-guest-ps target runs it). Exit 0 when every
    check holds, 1 otherwise; each offending site is printed path:line.

    Why static: Windows PowerShell 5.1, under $ErrorActionPreference =
    'Stop', turns ANY line a native command writes to stderr into a
    terminating error once stderr is redirected (2>&1, 2>$null, *>&1) -
    measured on the guest 2026-11-30, where it killed stage 32 on pip's PATH
    warning. PowerShell 7 does not, so no test running the scripts under pwsh
    can see it. What can be checked is the shape of the code.

    The rule, on the real PowerShell AST of every console/guest/**/*.ps1:
    a redirection of the Error (or All) stream is accepted only if the
    innermost enclosing script block that assigns $ErrorActionPreference at
    its top level, before the redirection, assigns 'Continue' or
    'SilentlyContinue'. Invoke-Native (provision/assets/native.ps1) is the
    shared form; a standalone script that cannot dot-source it scopes the
    'Continue' inline the same way. An assignment nested in if/try/loop does
    not count: it may not have run.
#>
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Guest = Join-Path (Split-Path -Parent $Here) 'guest'
$Lenient = @('Continue', 'SilentlyContinue')

function Get-TopLevelStatements([System.Management.Automation.Language.ScriptBlockAst]$Block) {
    foreach ($named in @($Block.BeginBlock, $Block.ProcessBlock, $Block.EndBlock)) {
        if ($named) { $named.Statements }
    }
}

# The value the innermost assigning block gives $ErrorActionPreference before
# $Offset, or $null when no enclosing block assigns it (the caller's value).
function Get-EffectivePreference($Ast) {
    $offset = $Ast.Extent.StartOffset
    for ($node = $Ast.Parent; $node; $node = $node.Parent) {
        if ($node -isnot [System.Management.Automation.Language.ScriptBlockAst]) { continue }
        $last = $null
        foreach ($st in (Get-TopLevelStatements $node)) {
            if ($st.Extent.EndOffset -gt $offset) { break }
            if ($st -is [System.Management.Automation.Language.AssignmentStatementAst] -and
                $st.Left -is [System.Management.Automation.Language.VariableExpressionAst] -and
                $st.Left.VariablePath.UserPath -eq 'ErrorActionPreference') { $last = $st }
        }
        if ($last) {
            $value = $last.Right.Find({ $args[0] -is [System.Management.Automation.Language.StringConstantExpressionAst] }, $true)
            if ($value) { return $value.Value }
            return '<not a constant>'
        }
    }
    return $null
}

function Find-UnscopedRedirections([System.Management.Automation.Language.ScriptBlockAst]$Root) {
    $redirections = $Root.FindAll({
        $r = $args[0]
        $r -is [System.Management.Automation.Language.RedirectionAst] -and
            $r.FromStream -in @('Error', 'All')
    }, $true)
    foreach ($r in $redirections) {
        if ((Get-EffectivePreference $r) -notin $Lenient) { $r }
    }
}

function Find-InSource([string]$Source) {
    $t = $null; $e = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseInput($Source, [ref]$t, [ref]$e)
    if ($e.Count) { throw "fixture does not parse: $($e[0].Message)" }
    @(Find-UnscopedRedirections $ast).Count
}

$failures = New-Object System.Collections.ArrayList
function Check([string]$Label, $Got, $Want) {
    if ($Got -ne $Want) { [void]$failures.Add("${Label}: got '$Got', want '$Want'") }
}

# --- The rule itself, on fixtures: it must be able to fail.
Check 'bare 2>&1 under Stop is flagged' (Find-InSource "`$ErrorActionPreference = 'Stop'`n& `$x --version 2>&1") 1
Check '2>$null is flagged too' (Find-InSource "`$ErrorActionPreference = 'Stop'`n& `$x 2>`$null") 1
Check '*>&1 is flagged too' (Find-InSource "& `$x *>&1") 1
Check 'stdout-only redirection is not' (Find-InSource "& `$x > `$null") 0
Check 'no assignment at all is flagged (the caller may be Stop)' (Find-InSource "& `$x 2>&1") 1
Check 'the Invoke-Native body passes' (Find-InSource @'
function Invoke-Native {
    param([scriptblock]$Command)
    $ErrorActionPreference = 'Continue'
    & $Command 2>&1 | ForEach-Object { "$_" }
}
'@) 0
Check 'an inline Continue block passes' (Find-InSource "`$ErrorActionPreference = 'Stop'`n& { `$ErrorActionPreference = 'Continue'; & `$x 2>&1 }") 0
Check 'Continue AFTER the call does not count' (Find-InSource "& { & `$x 2>&1; `$ErrorActionPreference = 'Continue' }") 1
Check 'Continue set back to Stop before the call does not count' (Find-InSource "& { `$ErrorActionPreference = 'Continue'; `$ErrorActionPreference = 'Stop'; & `$x 2>&1 }") 1
Check 'Continue inside an if does not count' (Find-InSource "if (`$y) { `$ErrorActionPreference = 'Continue' }`n& `$x 2>&1") 1
Check 'an inner Stop wins over an outer Continue' (Find-InSource "`$ErrorActionPreference = 'Continue'`nfunction f { `$ErrorActionPreference = 'Stop'; & `$x 2>&1 }") 1

# --- The helper's contract, run for real. pwsh 7 does not reproduce the 5.1
# termination, so this proves the output and exit-code half only: both
# streams come back as strings, and $LASTEXITCODE reaches the caller.
. (Join-Path $Guest 'provision/assets/native.ps1')
$out = @(Invoke-Native { sh -c 'echo out; echo err 1>&2; exit 3' })
Check 'Invoke-Native: exit code reaches the caller' $LASTEXITCODE 3
Check 'Invoke-Native: stdout and stderr both returned' (($out -contains 'out') -and ($out -contains 'err')) $true
Check 'Invoke-Native: lines are strings' (@($out | Where-Object { $_ -isnot [string] }).Count) 0
Check 'Invoke-Native: the caller keeps Stop' $ErrorActionPreference 'Stop'

# --- The guest scripts.
$files = @(Get-ChildItem -Path $Guest -Recurse -Filter '*.ps1')
Check 'guest scripts found' ($files.Count -gt 20) $true
Check 'the shared helper exists' (Test-Path (Join-Path $Guest 'provision/assets/native.ps1')) $true
foreach ($f in $files) {
    $t = $null; $e = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$t, [ref]$e)
    if ($e.Count) { [void]$failures.Add("$($f.FullName): does not parse"); continue }
    foreach ($r in @(Find-UnscopedRedirections $ast)) {
        [void]$failures.Add(("{0}:{1}: stderr redirection '{2}' outside a 'Continue' scope - use Invoke-Native (provision/assets/native.ps1)" -f
            $f.FullName, $r.Extent.StartLineNumber, $r.Extent.Text))
    }
}

if ($failures.Count -gt 0) {
    "test_native_stderr: $($failures.Count) failure(s)"
    $failures | ForEach-Object { "  $_" }
    exit 1
}
"test_native_stderr: all checks passed ($($files.Count) guest scripts)"
exit 0
