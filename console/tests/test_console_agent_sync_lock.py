#!/usr/bin/env python3
"""guest/agent_sync.py: one pass at a time on the host (agent_sync_lock.py).

Reproduces the 2026-11-30 overlap: the unit and a hand-run pass staged the
same content-addressed binary on the Console share; the guest's mutex
deferred the second, whose unstage then deleted the binary the first one's
guest transaction still had to copy, and the first ended "refused".

Here pass A stages for real on a temporary share, and while its guest call
is "running" pass B starts. Without a host lock B stages, is deferred by the
guest, unstages, and A's binary is gone. With it, B touches nothing.

Run: python3 console/tests/test_console_agent_sync_lock.py
"""
import contextlib
import fcntl
import io
import os
import subprocess
import sys
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from agent_sync_fixture import (  # noqa: E402
    CONSOLE, OLD, WORK, FakeHost, agent_sync, args, desk_installed, guest,
    key_of, publish, reset_state, state, view)

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


class StagingHost(FakeHost):
    """A fake guest over the REAL staging code, on a real temporary share."""

    def share_source(self):
        share = WORK / "share"
        share.mkdir(exist_ok=True)
        return share

    def stage(self, published, share, with_binary=True, bundle=None, parts=()):
        self.calls.append("stage")
        return guest.stage(published, share, with_binary, bundle, parts)

    def unstage(self, staged):
        self.calls.append("unstage")
        guest.unstage(staged)


class PassA(StagingHost):
    """Its guest call is where pass B starts, as the manual run did."""

    def run_update(self, staged, published, rollback=False, prune=False):
        self.calls.append("update")
        before = (WORK / "state.json").read_text()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.b_exit = agent_sync.sync(args(), self.b)
        self.b_output = out.getvalue()
        self.b_state_untouched = (WORK / "state.json").read_text() == before
        if not staged.host_binary.exists():
            return 30, f"RESULT refused Cannot find path '{staged.guest_binary}'"
        return 0, "RESULT updated"


desk_installed()
NEW = publish(b"new agent")
reset_state({"adopted": True})
b = StagingHost(view=view(sha=OLD),
                update=(20, "RESULT deferred: another agent update is running in this guest"))
a = PassA(view=view(sha=OLD))
a.b = b
with contextlib.redirect_stdout(io.StringIO()):
    a_exit = agent_sync.sync(args(), a)

check("overlap: the first pass completes", a_exit, 0)
check("overlap: the first pass records the delivery",
      state().get("guest", {}).get("bundle"), key_of(NEW))
check("overlap: the first pass is not held", "held" in state(), False)
check("overlap: the second pass exits as a waiting state", a.b_exit, 0)
check("overlap: the second pass never contacts libvirt, the share or the guest",
      b.calls, [])
check("overlap: the second pass leaves the state file alone", a.b_state_untouched, True)
check("overlap: the second pass says why it did nothing",
      "another agent-sync run is in progress on this host" in a.b_output, True)
check("overlap: the first pass staged, updated, unstaged",
      a.calls, ["domstate", "probe", "stage", "update", "unstage"])

# --- the lock is released when the pass ends: the next one runs ----------------
reset_state({"adopted": True})
c = StagingHost(view=view(sha=OLD))
with contextlib.redirect_stdout(io.StringIO()):
    check("after a pass: the next one runs", agent_sync.sync(args(), c), 0)
check("after a pass: the next one reaches the guest", "update" in c.calls, True)

# --- across processes, from the command line ------------------------------------
# The test holds the lock the way a running unit would; the CLI never gets as
# far as virsh. A plain pass is waiting (0); --reject, which no timer tick
# replays, needs the operator to run it again (1).
script = CONSOLE / "guest" / "agent_sync.py"
reset_state({"adopted": True})
before = (WORK / "state.json").read_text()
# Taken with flock(2) directly, not through agent_sync_lock: what is pinned
# is the contract with any other holder, whatever code it runs.
lock = pathlib.Path(os.environ["NIVUUS_AGENT_SYNC_LOCK"])
lock.parent.mkdir(parents=True, exist_ok=True)
with open(lock, "a") as holder:
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for flags, want in (([], 0), (["--dry-run"], 0), (["--retry"], 0),
                        (["--reject"], 1)):
        proc = subprocess.run([sys.executable, str(script), *flags],
                              capture_output=True, text=True, env=os.environ.copy(),
                              timeout=60)
        label = f"cli {' '.join(flags) or '(plain)'}"
        check(f"{label}: exit", proc.returncode, want)
        check(f"{label}: says another run is in progress",
              "another agent-sync run is in progress on this host" in proc.stdout, True)
        if flags and flags[0] in ("--retry", "--reject"):
            check(f"{label}: says the flag was not applied",
                  f"{flags[0]} was not applied" in proc.stdout, True)
        check(f"{label}: stderr is empty", proc.stderr, "")
check("cli: no deferred pass touched the state file",
      (WORK / "state.json").read_text(), before)

# --- a lock that cannot be opened is an error, never a silent pass -------------
os.environ["NIVUUS_AGENT_SYNC_LOCK"] = str(WORK / "state.json" / "agent-sync.lock")
try:
    agent_sync.sync(args(), StagingHost(view=view(sha=OLD)))
    failures.append("unopenable lock: the pass ran anyway")
except guest.SyncError as exc:
    check("unopenable lock: the error names the lock", "agent-sync lock" in str(exc), True)

if failures:
    for line in failures:
        print("FAIL", line)
    sys.exit(1)
print("test_console_agent_sync_lock: all checks passed")
