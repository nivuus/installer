"""A fake pywinrm for winrm_exec.py: records what would reach the guest.

It models the two channels pywinrm offers, so a suite can say which one a
script took. `command_lines` is every command line the guest's cmd.exe would
receive, built the way pywinrm 0.5 builds it (Session.run_ps encodes the
script into `powershell -encodedcommand <base64 of UTF-16LE>`); `stdin` is
what Protocol.send_command_input delivered. cmd.exe refuses a line longer
than CMD_LINE_MAX characters (Microsoft, "Command prompt (Cmd.exe)
command-line string limitation"): that is the guest's error "The command
line is too long." seen in production on 2026-12-01.
"""
from __future__ import annotations

import base64
import contextlib
import io
import sys

CMD_LINE_MAX = 8191


class Recorder:
    def __init__(self):
        self.command_lines: list[str] = []
        self.stdin: list[tuple[bytes, bool]] = []
        self.closed_shells = 0

    def stdin_text(self) -> str:
        """The script the guest's bootstrap decodes from stdin."""
        data = b"".join(chunk for chunk, _ in self.stdin)
        return base64.b64decode(data).decode("utf-8")


class FakeProtocol:
    def __init__(self, rec: Recorder):
        self.rec = rec

    def open_shell(self):
        return "shell-1"

    def run_command(self, shell_id, command, arguments=(), console_mode_stdin=True,
                    skip_cmd_shell=False):
        self.rec.command_lines.append(command)
        return "command-1"

    def send_command_input(self, shell_id, command_id, stdin_input, end=False):
        self.rec.stdin.append((stdin_input, end))

    def get_command_output(self, shell_id, command_id):
        return b"", b"", 0

    def cleanup_command(self, shell_id, command_id):
        pass

    def close_shell(self, shell_id):
        self.rec.closed_shells += 1


def fake_winrm(rec: Recorder):
    """A stand-in for the `winrm` module, recording into `rec`."""

    class Response:
        def __init__(self, args):
            self.std_out, self.std_err, self.status_code = args

    class Session:
        def __init__(self, url, auth, transport, server_cert_validation):
            self.protocol = FakeProtocol(rec)

        def run_cmd(self, command, args=()):
            rec.command_lines.append(command)
            return Response((b"", b"", 0))

        def run_ps(self, script):
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            return self.run_cmd(f"powershell -encodedcommand {encoded}")

        def _clean_error_msg(self, msg):
            return msg

    class Module:
        pass

    Module.Session = Session
    Module.Response = Response
    return Module


def run_main(winrm_exec, argv, pass_file) -> tuple[Recorder, int, str]:
    """winrm_exec.main() against the fake; (recorder, exit code, stderr)."""
    rec = Recorder()
    saved = winrm_exec.winrm, sys.argv, winrm_exec.PASS_FILE
    winrm_exec.winrm = fake_winrm(rec)
    winrm_exec.PASS_FILE = str(pass_file)
    sys.argv = argv
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = winrm_exec.main()
    finally:
        winrm_exec.winrm, sys.argv, winrm_exec.PASS_FILE = saved
    return rec, rc, err.getvalue()
