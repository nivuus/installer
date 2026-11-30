"""What the guest's provisioning stamps say, read from one WinRM answer.

host/guest-ready-watch.py reads C:\\nivuus\\state in a single WinRM call and
hands the text here. The parsing lives in the package tree, not in the
watch: the watch is deployed standalone under /usr/local/sbin and imports
this module lazily from /opt/nivuus-packages/console/guest/, exactly as it
already imports payload.PROVISION_VERSION.

The answer is one "==<file name>==" header per file followed by its lines:
provision.started, PROVISION.failed, and every *.done stamp the sequence
left (PROVISION.done, written by 99-marker.ps1, included). See
STATE_SCRIPT for the PowerShell that produces it.

Pure functions, standard library only: no I/O here.
"""
from __future__ import annotations

import datetime
import re

STATE_DIR_GUEST = r"C:\nivuus\state"
STARTED_NAME = "provision.started"
FAILURE_NAME = "PROVISION.failed"
MARKER_NAME = "PROVISION.done"

# Lists the directory instead of naming a stamp: the stage a failure names
# is guest-written text, and it is never interpolated into a command.
STATE_SCRIPT = (
    f"$d = '{STATE_DIR_GUEST}'; "
    f"$names = @('{STARTED_NAME}', '{FAILURE_NAME}') + @(Get-ChildItem "
    "-LiteralPath $d -Filter '*.done' -File -ErrorAction SilentlyContinue | "
    "ForEach-Object { $_.Name }); "
    "foreach ($n in $names) { $p = Join-Path $d $n; "
    "if (Test-Path -LiteralPath $p) { \"==$n==\"; Get-Content -LiteralPath $p } }"
)

_VERSION_RE = re.compile(r"(?m)^provision_version=(\S+)\s*$")


def sections(state_text: str | None) -> dict[str, list[str]]:
    """{file name: its non-empty lines} from STATE_SCRIPT's output."""
    found: dict[str, list[str]] = {}
    if not isinstance(state_text, str):
        return found
    current = None
    for line in state_text.splitlines():
        line = line.strip()
        if line.startswith("==") and line.endswith("==") and len(line) > 4:
            current = line[2:-2]
            found[current] = []
        elif current is not None and line:
            found[current].append(line)
    return found


def guest_time(value: str | None) -> datetime.datetime | None:
    """A PowerShell `Get-Date -Format o` value, or None. Its 7 fractional
    digits are accepted by fromisoformat (Python 3.11+)."""
    try:
        return datetime.datetime.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _fields(lines: list[str]) -> dict[str, str]:
    return dict(item.split("=", 1) for item in lines if "=" in item)


def _later(a: datetime.datetime | None, b: datetime.datetime | None) -> bool:
    """a is strictly after b; False when either is unknown or they cannot
    be compared (one carries an offset, the other does not)."""
    if a is None or b is None:
        return False
    try:
        return a > b
    except TypeError:
        return False


def _not_before(a: datetime.datetime | None, b: datetime.datetime | None) -> bool:
    return a is not None and b is not None and (a == b or _later(a, b))


def current_failure(state_text: str | None) -> dict | None:
    """{"stage", "error", "failed"} from a CURRENT PROVISION.failed, or None.

    run-all.ps1 writes PROVISION.failed when a stage throws and never
    removes it, so the file outlives the failure it describes. It is stale -
    not the guest's current state - when anything written after it proves
    the sequence went past that point:

      * a provision.started later than it: a new launch of the sequence;
      * a stamp of the very stage it names, not older than it: that stage
        has succeeded since (a resumed or a hand-run stage);
      * a PROVISION.done completed after it: the whole sequence finished.

    Measured on the production guest on 2026-11-30: PROVISION.failed for
    10-nvidia.ps1 at 18:37:10, provision.started at 18:36:45 - so the first
    rule alone kept it current - but 10-nvidia.ps1.done at 18:38:48 and
    PROVISION.done at 18:39:36. The watch reported that three-month-old
    failure as the guest's state.

    A timestamp that cannot be read is not evidence of staleness: the
    failure counts.
    """
    found = sections(state_text)
    if FAILURE_NAME not in found:
        return None
    fields = _fields(found[FAILURE_NAME])
    failed_at = guest_time(fields.get("failed"))
    stage = fields.get("stage", "")

    started = guest_time(next(iter(found.get(STARTED_NAME, [])), None))
    if _later(started, failed_at):
        return None
    if stage and f"{stage}.done" in found:
        stamp = guest_time(next(iter(found[f"{stage}.done"]), None))
        if _not_before(stamp, failed_at):
            return None
    marker = _fields(found.get(MARKER_NAME, []))
    if _later(guest_time(marker.get("completed")), failed_at):
        return None
    return {"stage": stage or "?", "error": fields.get("error", "?"),
            "failed": fields.get("failed", "?")}


def marker_version(marker_text: str | None) -> str | None:
    """The provision_version a PROVISION.done carries, or None when there is
    no marker (or no such line in it)."""
    if not isinstance(marker_text, str):
        return None
    match = _VERSION_RE.search(marker_text)
    return match.group(1) if match else None
