"""The leaf of console/hardware.py's modules: running a probe, reading a number.

Every hw_*.py module imports this one, and this one imports none of them.
HardwareError lives here so that each of them can raise it; hardware.py
re-exports it, which is where callers catch it.

`_run` and `_read_int` are copied from installer/common/hardware.py rather
than imported. That duplication is deliberate: this package must run on a
Debian that has never seen the Nivuus engine, so it may not import from it.
"""
from __future__ import annotations

import shutil
import subprocess
from typing import Optional


def _run(cmd: list[str], timeout: int = 10) -> str:
    """Run a command, return stdout (stripped). Empty string on any failure."""
    if not shutil.which(cmd[0]):
        return ""
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
        return out.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return ""


def _read_int(path: str) -> Optional[int]:
    try:
        with open(path) as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


class HardwareError(RuntimeError):
    """Raised when detection cannot answer safely and must not guess."""
