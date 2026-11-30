"""One pass at a time on this host, for each syncer that stages on the
Console share.

A guest-side lock never protects host-side files. A syncer pass stages files
on the Console share, calls the guest, then deletes what it staged in a
`finally`; two passes of the same syncer that overlap therefore share their
staging directory (each stages the same file name, and each one's cleanup
deletes it) and their state file (each reads, decides, then writes it
whole). On 2026-11-30 agent_sync.py's unit (started by its path unit after
`nivuus update desk`) and a hand-run pass overlapped: update-agent.ps1's
guest mutex deferred the second one, whose unstage then removed the binary
the first one's guest transaction was about to copy, and the first ended
"refused" and was held for the boot. smartmontools_sync.py had the same
shape in its own staging directory.

So each syncer runs its whole pass, from the first read of its state file to
the last write, under an exclusive flock(2) on its own file in /run/nivuus.
One lock per syncer, not one for the share: the syncers stage in distinct
directories (.nivuus-agent, .nivuus-tools) and keep distinct state files,
so nothing one of them touches is touched by the other, and a shared lock
would only make a smartctl install wait behind an agent update's 15 min
guest call for no file in common.

Non-blocking: a pass can hold the lock for its guest call's ceiling, and a
unit start queued behind that would run into its own TimeoutStartSec. The
lock is released by the kernel when the process exits, whatever the way it
exits, so it never goes stale; the file itself is never removed (removing
it would let a third pass lock a new inode while the second still holds the
old one).

Standard library only.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
from dataclasses import dataclass
from pathlib import Path


class LockError(RuntimeError):
    """The lock file cannot be opened at all (not: it is taken)."""


@dataclass(frozen=True)
class HostLock:
    name: str       # the syncer, as its log lines name it ("agent-sync")
    env: str        # the variable that overrides the path (the tests use it)
    default: str    # the path in production, under /run/nivuus

    def path(self) -> Path:
        return Path(os.environ.get(self.env) or self.default)

    def deferred_message(self) -> str:
        """What a pass that found the lock taken logs."""
        return (f"deferred: another {self.name} run is in progress on this host "
                f"(lock {self.path()}); nothing was done")

    @contextlib.contextmanager
    def exclusive(self):
        """Yields True while this process holds the lock, False when another
        pass holds it (nothing is waited for). Raises LockError when the
        lock file cannot be created, opened or locked."""
        path = self.path()
        try:
            # Default mode, never chmod: /run/nivuus also holds the
            # nivuus-vm-control socket, whose group access is not ours to change.
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        except OSError as exc:
            raise LockError(f"cannot open the {self.name} lock {path} ({exc})") from exc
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
