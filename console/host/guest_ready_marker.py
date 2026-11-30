"""What the guest itself says, read over WinRM: its marker and its state.

Split out of guest-ready-watch.py. Every read goes through
console/guest/winrm_exec.py and answers in three ways, which the watch's
journal lines keep apart: None (WinRM unreachable), a WinrmClientFailure
(reached, but the command was refused) or the text the guest returned.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

from guest_ready_package import guest_module

# The provisioning marker's path in the guest, and the tool used to read it
# over WinRM. Same file 99-marker.ps1 writes, same tool testdomain.py's
# _marker_present() already uses for the same reason - see
# guest-ready-watch.py's module docstring.
MARKER_PATH = r"C:\nivuus\state\PROVISION.done"

# What run-all.ps1 leaves next to it (provision.started, PROVISION.failed,
# the per-stage *.done stamps) is read and parsed by
# console/guest/provision_state.py. See provisioning_failure().
STATE_DIR_GUEST = r"C:\nivuus\state"
FAILURE_NAME = "PROVISION.failed"
WINRM_EXEC = "/opt/nivuus-packages/console/guest/winrm_exec.py"

# The password winrm_exec.py needs is the one console/guest_steps.py's
# 'secrets' step ALREADY wrote. winrm_exec.py's own default IS that file
# (console/guest_secrets.py, the single source of the path), so this module
# names no password file at all: a copy here could only drift from it.

# Hardcoded, English, literal strings winrm_exec.py itself prints on stderr
# when it could not even reach the guest to run the command - as opposed to
# the remote command's OWN (locale-dependent, unpredictable) error text when
# WinRM answered but the marker file does not exist. read_marker() below
# tells the two apart by these prefixes, never by return code: winrm_exec.py
# returns 1 in both cases (a "file not found" `type` also exits 1), so the
# return code alone cannot distinguish them - only these fixed messages can.
_WINRM_UNREACHABLE_PREFIXES = (
    "error: cannot reach guest",
    "error: password file not found",
)

# The client DID reach the guest but could not run the command. Copies of
# winrm_exec.py's AUTH_PREFIX / PROTOCOL_PREFIX (guest-ready-watch.py runs
# standalone, see guest_ready_package.DOMAIN_PY), pinned against them by
# test_console_guest_ready.py.
AUTH_REFUSED = "authentication"
PROTOCOL_ERROR = "protocol"
_WINRM_CLIENT_FAILURE_PREFIXES = {
    "error: guest rejected the credentials": AUTH_REFUSED,
    "error: WinRM protocol error": PROTOCOL_ERROR,
}


class WinrmClientFailure:
    """read_marker()'s answer when WinRM was reached but refused the command
    (wrong password, protocol error): neither "unreachable" (None) nor "the
    guest answered" (a string), and named in the journal as what it is."""

    def __init__(self, cause: str, detail: str):
        self.cause = cause
        self.detail = detail


def marker_says_ready(marker_text: str, expected: str) -> bool:
    """Pure, no I/O: true iff marker_text carries a WHOLE LINE reading
    provision_version=<expected>.

    Version-checked on purpose, per guest-ready-watch.py's docstring - a
    rebuild boots
    a disk that already holds the PREVIOUS run's marker, so presence alone
    proves nothing about THIS run. An absent or empty marker_text (the
    guest never wrote one, or read_marker() below could not reach it)
    naturally contains no such line and returns False.

    The match is anchored to a full line, not a bare substring: a plain
    `"provision_version=B3" in text` would also match a marker carrying
    "provision_version=B30" (B3 is a prefix of B30), which is exactly the
    kind of false positive this whole check exists to rule out.
    """
    pattern = re.compile(
        r"(?m)^provision_version=" + re.escape(expected) + r"\s*$")
    return pattern.search(marker_text) is not None


def read_marker(ip: str, run=subprocess.run) -> str | WinrmClientFailure | None:
    """The provisioning marker's raw content, read over WinRM - or None
    when WinRM itself could not be reached (connection failure, or a
    missing GUEST_PASS_FILE), as opposed to "" (or any text without the
    expected line) when WinRM DID answer but the marker is not there yet,
    or not at the expected version - or a WinrmClientFailure when WinRM was
    reached but refused the command. These are deliberately told apart:
    "the guest has not spoken at all" and "it has spoken but is not done"
    call for different journal lines - see guest-ready-watch.py's main().

    Same tool testdomain.py's _marker_present() already uses for the same
    check: console/guest/winrm_exec.py, which reads its password from a
    FILE (its own default, the one activate writes), never from argv - so
    GUEST_IP is passed through the environment here too, never on the
    command line.
    """
    return _winrm_read(ip, "cmd", f"type {MARKER_PATH}", run)


def read_provisioning_state(ip: str, run=subprocess.run
                            ) -> str | WinrmClientFailure | None:
    """provision.started, PROVISION.failed and every *.done stamp in the
    guest's state directory, as one "==name==" section each; same None /
    WinrmClientFailure contract as read_marker(). The script and its
    parser live in console/guest/provision_state.py."""
    return _winrm_read(ip, "ps", guest_module("provision_state").STATE_SCRIPT, run)


def _winrm_read(ip: str, kind: str, command: str, run
                ) -> str | WinrmClientFailure | None:
    proc = run([sys.executable, WINRM_EXEC, kind, command],
              capture_output=True, text=True,
              env=dict(os.environ, GUEST_IP=ip, LC_ALL="C"))
    stderr = getattr(proc, "stderr", "") or ""
    if stderr.startswith(_WINRM_UNREACHABLE_PREFIXES):
        return None
    for prefix, cause in _WINRM_CLIENT_FAILURE_PREFIXES.items():
        if stderr.startswith(prefix):
            return WinrmClientFailure(cause, stderr.strip().splitlines()[0])
    return getattr(proc, "stdout", "") or ""


def provisioning_failure(state_text: str | None) -> dict | None:
    """{"stage", "error", "failed"} from a CURRENT PROVISION.failed in
    read_provisioning_state()'s output, or None - see
    provision_state.current_failure() for what makes one stale."""
    return guest_module("provision_state").current_failure(state_text)
