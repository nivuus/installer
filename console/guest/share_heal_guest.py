"""What share_heal.py touches: libvirt and the guest, nothing else.

Kept apart from the decision logic so the tests can drive that logic with
fakes of exactly these seams (`Host` below). The libvirt and WinRM plumbing
is agent_sync_guest.py's, reused rather than copied: same client, same exit
codes, same "unreachable" contract.
"""
from __future__ import annotations

import base64
import json
import re
import sys
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agent_sync_guest as base  # noqa: E402
from agent_sync_guest import GuestUnreachable, SyncError  # noqa: E402,F401

SCRIPT = HERE / "share-heal.ps1"
SERVICE_PREFIX = "NivuusShare_"

# A probe reads one entry per share; a repair restarts services and waits up
# to RESTART_WAIT_S for their letters. Ceilings for a stuck guest.
PROBE_TIMEOUT_S = 120
RESTART_WAIT_S = 30
REPAIR_TIMEOUT_S = 300

# The script travels inside ONE command line: pywinrm's run_ps sends
# `powershell -encodedcommand <base64 of UTF-16LE>` through cmd.exe, whose
# line is capped at 8191 characters (Microsoft, "Command prompt (Cmd.exe)
# command-line string limitation"). It cannot be staged on a share instead:
# the share is what may be dead.
CMD_LINE_MAX = 8191
# winrm_exec.py's own preamble, prepended before encoding.
_PREAMBLE = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "

_TAG_RE = re.compile(r"[A-Za-z0-9]{1,32}")
_LETTER_RE = re.compile(r"[D-Z]")


@dataclass(frozen=True)
class Share:
    tag: str
    letter: str


@dataclass(frozen=True)
class ShareView:
    tag: str
    ok: bool                    # one directory entry was read through it
    error: str | None           # what the read raised, verbatim
    service: str | None         # NivuusShare_<tag>'s status; None = absent
    restart_error: str | None   # what Restart-Service raised, if asked


def declared_shares(domain_xml: str, table) -> list[Share]:
    """The shares to watch: those of `table` (domain.py's SHARES, which
    35-shares.ps1 mirrors) whose tag the LIVE domain actually carries. A
    domain without a <filesystem> for a tag is a legitimate configuration;
    its letter is never expected, so never healed."""
    root = ElementTree.fromstring(domain_xml)
    tags = {t.get("dir") for fs in root.iter("filesystem")
            for t in [fs.find("target")] if t is not None}
    shares = []
    for entry in table:
        if entry["tag"] not in tags:
            continue
        if not (_TAG_RE.fullmatch(entry["tag"]) and _LETTER_RE.fullmatch(entry["letter"])):
            raise SyncError(f"share {entry!r} is not a plain tag and drive letter; "
                            "it is not put on a guest command line")
        shares.append(Share(entry["tag"], entry["letter"]))
    return shares


def command(shares, restart=(), wait_s: int = RESTART_WAIT_S) -> str:
    """The PowerShell sent to the guest: share-heal.ps1 as a script block,
    called with the shares as `Tag=X:\\` pairs."""
    spec = ";".join(f"{s.tag}={s.letter}:\\" for s in shares)
    names = ",".join(f"'{t}'" for t in restart)
    body = SCRIPT.read_text(encoding="ascii")
    cmd = f"& {{\n{body}\n}} -Spec '{spec}' -Restart @({names}) -WaitS {int(wait_s)}"
    encoded = base64.b64encode((_PREAMBLE + cmd).encode("utf-16-le")).decode("ascii")
    line = f"powershell -encodedcommand {encoded}"
    if len(line) > CMD_LINE_MAX:
        raise SyncError(f"{SCRIPT.name} no longer fits one guest command line "
                        f"({len(line)} > {CMD_LINE_MAX} characters): shorten it")
    return cmd


def parse_views(stdout: str) -> list[ShareView]:
    try:
        data = json.loads(stdout.strip())
        if isinstance(data, dict):      # PowerShell 5.1 unwraps a one-element array
            data = [data]
        return [ShareView(tag=d["tag"], ok=bool(d["ok"]), error=d["error"] or None,
                          service=d["service"] or None,
                          restart_error=d["restart_error"] or None)
                for d in data]
    except (ValueError, KeyError, TypeError) as exc:
        raise SyncError(f"unreadable share report from the guest {stdout.strip()!r}: "
                        f"{exc}") from exc


def _run(shares, restart, timeout) -> list[ShareView]:
    code, out, err = base.winrm("ps", command(shares, restart), timeout)
    if code != 0:
        raise SyncError(f"the share script failed in the guest (exit {code}): "
                        f"{(err or out).strip()}")
    return parse_views(out)


def probe(shares) -> list[ShareView]:
    return _run(shares, (), PROBE_TIMEOUT_S)


def repair(shares, tags) -> list[ShareView]:
    return _run(shares, tuple(tags), REPAIR_TIMEOUT_S)


def live_shares() -> list[Share]:
    import domain   # jinja2 at import time: only the production path pays it
    proc = base._run(["virsh", "dumpxml", base.VM_NAME])
    if proc.returncode != 0:
        raise SyncError(f"virsh dumpxml {base.VM_NAME} failed: {proc.stderr.strip()}")
    return declared_shares(proc.stdout, domain.SHARES)


class Host:
    """The production seams, bundled so the tests can replace them."""
    domain_state = staticmethod(base.domain_state)
    domain_id = staticmethod(base.domain_id)
    shares = staticmethod(live_shares)
    probe = staticmethod(probe)
    repair = staticmethod(repair)
