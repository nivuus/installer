#!/usr/bin/env python3
# policy: allow-fr-file - ruled 2026-09-05, reason below.
# This marker is the escape hatch the socle PROVIDES, and it requires a
# written reason: it is a named, dated exception, not the control being
# lowered. The real translation is tracked in docs/console-dettes.md
# under CI-3.
# 1 line, and it is a FALSE POSITIVE of the engine: the line is English and
# holds French only inside the quoted example string ("; Ecrit par
# << retro >>"), which is the DATA this file describes. The per-line
# 'policy: allow-fr' marker has no effect inside a string, hence the
# file-level exemption.

"""Run one command in the Windows guest over WinRM.

/usr/local/bin/winrm speaks Basic only, which the guest does not enable:
Enable-PSRemoting offers Negotiate. pywinrm with the ntlm transport negotiates
correctly (measured 2026-08-22, Basic returned 401).

The password is read from a file, never from argv, so it cannot leak into the
process table or shell history.

ENCODING, measured 2026-08-29, and it has two halves. Reading the guest's
own settings.ini here returned "; A%crit par A. retro A." while the same
file, pulled as raw bytes, is clean UTF-8: "; Ecrit par << retro >>". The
file was never corrupt, the readback was.

  1. TRANSPORT, handled below: PowerShell encodes stdout in the guest's ANSI
     code page, and this tool decodes UTF-8. Every command therefore carries
     a preamble that makes the guest emit UTF-8 (chcp 65001 for cmd).
  2. READING, which only the CALLER can fix: Windows PowerShell 5.1 reads a
     BOM-less file as ANSI, so a UTF-8 file is already a wrong string before
     any transport. Pass -Encoding UTF8 to Get-Content. Without it the
     preamble below faithfully transports mojibake.

This is not cosmetic: this repository writes its guest-side comments in
French, so a measurement that reads them back sees garbage, and may "fix" a
file that was never broken.

THE SCRIPT NEVER RIDES THE COMMAND LINE (2026-12-01). pywinrm's run_ps sends
`powershell -encodedcommand <base64 of the UTF-16LE script>` through cmd.exe,
whose line stops at 8191 characters (Microsoft, "Command prompt (Cmd.exe)
command-line string limitation"): about 3 KB of script, so the witness
retro_sync.py writes with an 11-line report already failed with "The command
line is too long." The ps mode therefore runs a FIXED bootstrap
(BOOTSTRAP_PS) and feeds the script on the command's stdin, through the WinRM
Send operation - the way Ansible's winrm connection plugin feeds its exec
wrapper. The script travels as base64 of its UTF-8 bytes, so no console code
page touches it, in chunks of STDIN_CHUNK bytes, well under the WinRM
envelope (MaxEnvelopeSizekb, 500 KB by default).

The exit status keeps the -Command rule: a script that does not call `exit`
ends with 0 when its LAST statement succeeded and 1 when it failed. The
script runs dot-sourced inside the bootstrap, where that rule would see the
dot-sourcing instead, so EXIT_STATUS_TRAILER restates it after the script.
Measured against run_ps on the guest on 2026-12-01: same exit code and
stdout for exit N, throw, a failing cmdlet, a failing .NET call, a native
command's exit code, a failure followed by a success, an empty script and a
multi-line script block.

FAILURES OF THE CLIENT ITSELF are told apart, by a fixed English stderr
prefix and an exit code, so a consumer never reads a wrong password as a
network problem:

  error: cannot reach guest ...         exit 69  connection refused / timeout
  error: guest rejected the credentials exit 77  authentication (HTTP 401)
  error: WinRM protocol error ...       exit 76  any other WinRM/WS-Man error
  error: password file not found ...    exit 1   nothing was attempted

The remote command's own exit status is returned unchanged and may take any
value, so the stderr PREFIX is what identifies a client failure; the remote
command's stderr is always printed behind "[stderr]".

Usage: winrm_exec.py {cmd|ps} <command...>
Env:   GUEST_IP (default 192.168.3.2), GUEST_USER (default Administrator),
       GUEST_PASS_FILE (default: the file activate's `secrets` step writes,
       console/guest_secrets.py's ADMIN_PASSWORD_FILE)
"""
import base64
import os
import sys

import requests
import winrm
from winrm.exceptions import (
    AuthenticationError,
    WinRMError,
    WinRMOperationTimeoutError,
    WinRMTransportError,
)

# console/, for guest_secrets - the single source of the password path.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from guest_secrets import ADMIN_PASSWORD_FILE  # noqa: E402

IP = os.environ.get("GUEST_IP", "192.168.3.2")
USER = os.environ.get("GUEST_USER", "Administrator")
PASS_FILE = os.environ.get("GUEST_PASS_FILE", ADMIN_PASSWORD_FILE)

# See the docstring. sysexits(3) values: none of them is a code this tool
# used before, and EX_UNAVAILABLE / EX_PROTOCOL / EX_NOPERM say what they mean.
UNREACHABLE_PREFIX = "error: cannot reach guest"
AUTH_PREFIX = "error: guest rejected the credentials"
PROTOCOL_PREFIX = "error: WinRM protocol error"
EXIT_UNREACHABLE = 69
EXIT_PROTOCOL = 76
EXIT_AUTH = 77

# winrm_exec's own preamble: see ENCODING in the docstring.
PS_PREAMBLE = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
# The only thing the ps mode puts on the guest's command line, whatever the
# script: it reads the script from stdin and runs it in its own scope.
BOOTSTRAP_PS = (
    PS_PREAMBLE + ". ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString("
    "[Convert]::FromBase64String([Console]::In.ReadToEnd()))))")
# On its own line, so that a script ending in a comment cannot swallow it.
EXIT_STATUS_TRAILER = "\nif (-not $?) { exit 1 }"
STDIN_CHUNK = 64 * 1024


def run_ps(session, script: str):
    """Run `script` in the guest's PowerShell; its length is not bounded by
    any command line. See THE SCRIPT NEVER RIDES THE COMMAND LINE above."""
    protocol = session.protocol
    encoded = base64.b64encode(BOOTSTRAP_PS.encode("utf-16-le")).decode("ascii")
    payload = base64.b64encode((script + EXIT_STATUS_TRAILER).encode("utf-8"))
    chunks = [payload[i:i + STDIN_CHUNK]
              for i in range(0, len(payload), STDIN_CHUNK)]
    shell_id = protocol.open_shell()
    try:
        # console_mode_stdin=False: stdin is a pipe the bootstrap reads to
        # its end, not a console.
        command_id = protocol.run_command(
            shell_id, f"powershell -encodedcommand {encoded}",
            console_mode_stdin=False)
        for i, chunk in enumerate(chunks):
            protocol.send_command_input(shell_id, command_id, chunk,
                                        end=i == len(chunks) - 1)
        std_out, std_err, status_code = protocol.get_command_output(
            shell_id, command_id)
        protocol.cleanup_command(shell_id, command_id)
    finally:
        protocol.close_shell(shell_id)
    result = winrm.Response((std_out, std_err, status_code))
    if result.std_err:
        # What Session.run_ps does: PowerShell writes its errors as CLIXML.
        result.std_err = session._clean_error_msg(result.std_err)
    return result


def main() -> int:
    if len(sys.argv) < 3 or sys.argv[1] not in ("cmd", "ps"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        with open(PASS_FILE) as fh:
            password = fh.read().strip()
    except FileNotFoundError:
        print(f"error: password file not found: {PASS_FILE}", file=sys.stderr)
        return 1
    session = winrm.Session(
        f"http://{IP}:5985/wsman",
        auth=(USER, password),
        transport="ntlm",
        server_cert_validation="ignore",
    )
    # "-" reads the command from stdin: a script carrying data (covers, icons)
    # outgrows the kernel's 128 KiB cap on ONE argv string (E2BIG, measured
    # 2026-12-13), and stdin has no such cap.
    command = sys.stdin.read() if sys.argv[2:] == ["-"] else " ".join(sys.argv[2:])
    # The preamble goes BEFORE the command: set afterwards it would encode
    # nothing, the output being already written. See the docstring.
    try:
        if sys.argv[1] == "cmd":
            result = session.run_cmd("chcp 65001 >nul & " + command)
        else:
            result = run_ps(session, command)
    # Order matters: AuthenticationError is a WinRMError, and requests'
    # ConnectTimeout is both a ConnectionError and a Timeout. Anything else is
    # a bug of this tool and is left to raise, with its traceback.
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
        print(f"{UNREACHABLE_PREFIX} at {IP}:5985: {e}", file=sys.stderr)
        return EXIT_UNREACHABLE
    except AuthenticationError as e:
        print(f"{AUTH_PREFIX} at {IP}:5985 for user {USER} "
              f"(password file {PASS_FILE}): {e}", file=sys.stderr)
        return EXIT_AUTH
    except (WinRMTransportError, WinRMOperationTimeoutError, WinRMError,
            requests.exceptions.RequestException) as e:
        print(f"{PROTOCOL_PREFIX} from guest at {IP}:5985: "
              f"{type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_PROTOCOL
    out = result.std_out.decode("utf-8", "replace").strip()
    err = result.std_err.decode("utf-8", "replace").strip()
    if out:
        print(out)
    if err:
        print("[stderr]", err, file=sys.stderr)
    return result.status_code


if __name__ == "__main__":
    raise SystemExit(main())
