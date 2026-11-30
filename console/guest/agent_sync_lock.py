"""One agent_sync.py pass at a time on this host.

Two passes that overlap share everything that is not theirs alone: the
content-addressed staging directory on the Console share (both stage the same
G:\\.nivuus-agent\\agent-<sha256>.exe, and each one's unstage deletes it), and
the state file (each reads, decides, then writes it whole). update-agent.ps1's
mutex (Global\\nivuus-agent-update) only serialises the guest side: on
2026-11-30 the unit (started by its path unit after `nivuus update desk`) and
a hand-run pass overlapped; the guest deferred the second one, whose unstage
then removed the binary the first one's guest transaction was about to copy,
and the first ended "refused" and was held for the boot.

So the whole pass, from the first read of the state file to the last write,
dry runs and --adopt/--retry/--reject included, runs under an exclusive
flock(2) on a file in /run/nivuus. Non-blocking: a pass can hold it for the
guest call's 15 min ceiling, and a unit start queued behind that would run
into its own TimeoutStartSec. The lock is released by the kernel when the
process exits, whatever the way it exits, so it never goes stale; the file
itself is never removed (removing it would let a third pass lock a new inode
while the second still holds the old one).

Standard library only.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path

LOCK_ENV = "NIVUUS_AGENT_SYNC_LOCK"
LOCK_DEFAULT = "/run/nivuus/agent-sync.lock"


class LockError(RuntimeError):
    """The lock file cannot be opened at all (not: it is taken)."""


def lock_path() -> Path:
    return Path(os.environ.get(LOCK_ENV) or LOCK_DEFAULT)


@contextlib.contextmanager
def exclusive():
    """Yields True while this process holds the host-wide lock, False when
    another pass holds it (nothing is waited for). Raises LockError when the
    lock file cannot be created or opened."""
    path = lock_path()
    try:
        # Default mode, never chmod: /run/nivuus also holds the
        # nivuus-vm-control socket, whose group access is not ours to change.
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        raise LockError(f"cannot open the agent-sync lock {path} ({exc})") from exc
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        except OSError as exc:
            raise LockError(f"cannot lock {path} ({exc})") from exc
        yield True
    finally:
        os.close(fd)
