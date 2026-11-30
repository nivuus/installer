"""What every guest-build step is made of: the record, the refusal, the launch.

The leaf of the guest-build modules split out of guest_steps.py: each of them
imports this one, and this one imports none of them. guest_steps.py re-exports
every name here, which is where console/hooks/activate.py and the suites reach
them.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

# guest/domain.py's DOMAIN_NAME. Copied, not imported: see guest_steps.py's
# module docstring.
DOMAIN_NAME = "Windows"


class GuestBuildError(RuntimeError):
    """A refusal an operator can act on. Never a bare traceback."""


@dataclass
class Step:
    """One step: its name, whether it is already done, and what it would run.

    `command` is the argv this step WOULD launch, built here and never
    launched at plan time. `fingerprint` is only set on the build step.
    """
    name: str
    already_done: Callable[[], bool]
    run: Callable[[], None]
    command: list[str] | None = None
    fingerprint: Callable[[], str] | None = None
    description: str = ""


def default_virsh(*args: str) -> subprocess.CompletedProcess:
    """Run virsh with a C locale - `shut off` is a localized string."""
    env = dict(os.environ, LC_ALL="C", LANG="C")
    return subprocess.run(["virsh", *args], capture_output=True, text=True,
                          env=env, check=False)


def command_label(argv: list[str]) -> str:
    """Name a command the way an operator would: the thing that ran.

    argv[1] is the script only when argv[0] is an interpreter; for
    `virsh start Windows` it is the SUBCOMMAND, and naming it would report
    that "start exited with status 1".
    """
    head = Path(argv[0]).name
    if len(argv) > 1 and head.startswith("python"):
        return Path(argv[1]).name
    return head


# How much of a failed command's stderr its refusal quotes: enough for the
# one sentence a refusing script writes last (domain.py's guards are one
# line each), bounded so a command that dumps a traceback cannot bury the
# operator's single classified line under it.
STDERR_TAIL_LINES = 3
STDERR_TAIL_CHARS = 600


def stderr_tail(text: str) -> str:
    """The last few non-empty lines of `text`, joined, bounded in size."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    tail = " | ".join(lines[-STDERR_TAIL_LINES:])
    if len(tail) > STDERR_TAIL_CHARS:
        tail = "..." + tail[-STDERR_TAIL_CHARS:]
    return tail


def default_runner(argv: list[str], *,
                   env: Mapping[str, str] | None = None) -> None:
    """Launch a step's command, refusing loudly on a non-zero exit.

    `env` is optional and additive in spirit even though `subprocess.run`
    treats it as a full replacement: every caller that needs it (only the
    build step, for TMPDIR - see build_run) passes `dict(os.environ, ...)`
    itself, so PATH and the rest of the parent environment stay intact.
    Every other step passes None, which means "inherit unchanged", exactly
    the behaviour before this parameter existed.

    THE CHILD'S STDERR IS QUOTED IN THE REFUSAL. The packages engine keeps
    only the LAST line a hook writes to stderr (installer/packages/runner.py),
    and that line is the hook's own classification - so a command's own
    reason, written before it, never reached anyone: on 2026-11-30 `define`
    failed as "domain.py exited with status 1" and nothing more, while
    domain.py had said exactly which guard refused. The stream goes to a
    file, never a pipe (a long build could fill a pipe nobody drains), is
    passed through to this process's stderr unchanged, and its tail is folded
    into the GuestBuildError message.
    """
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8",
                                errors="replace") as err:
        proc = subprocess.run(argv, check=False, env=env, stderr=err)
        err.seek(0)
        captured = err.read()
    if captured:
        sys.stderr.write(captured)
        sys.stderr.flush()
    if proc.returncode != 0:
        tail = stderr_tail(captured)
        raise GuestBuildError(
            f"{command_label(argv)} exited with status {proc.returncode}: "
            f"{' '.join(argv)}" + (f" - {tail}" if tail else ""))
