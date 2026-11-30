#!/usr/bin/env python3
"""guest/smartmontools_sync.py: one pass at a time on the host (host_lock.py).

The overlap agent_sync.py met on 2026-11-30, in smartmontools_sync.py's own
staging directory: two passes stage the same pinned installer under
G:\\.nivuus-tools on the Console share, and each one's `finally` deletes it.
A pass run by hand while the timer's pass waits on the guest deletes the
installer the guest is about to run.

Here pass A stages for real on a temporary share, and while its guest call
is "running" pass B starts. Without a host lock B stages, runs, unstages,
and A's installer is gone. With it, B touches nothing.

Run: python3 console/tests/test_console_smartmontools_sync_lock.py
"""
import argparse
import contextlib
import fcntl
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
CONSOLE = HERE.parent
sys.path.insert(0, str(CONSOLE / "guest"))
sys.path.insert(0, str(CONSOLE))

WORK = pathlib.Path(tempfile.mkdtemp(prefix="smartmontools-sync-lock-"))
os.environ["NIVUUS_SMARTMONTOOLS_STATE"] = str(WORK / "state.json")
# Never the host's /run/nivuus: the suite runs as an ordinary user, and a
# pass in progress on the machine running it must not defer the suite's.
os.environ["NIVUUS_SMARTMONTOOLS_SYNC_LOCK"] = str(WORK / "run" / "smartmontools-sync.lock")

import smartmontools_sync as sync  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


ARGS = argparse.Namespace(dry_run=False)
PIN = sync.pinned()
VERSION = sync.pinned_version(PIN)
STATE = WORK / "state.json"
SHARE = WORK / "share"
SHARE.mkdir()
INSTALLER = WORK / "payload" / PIN.filename
INSTALLER.parent.mkdir()
INSTALLER.write_bytes(b"pinned installer")
STAGED = SHARE / sync.STAGING_DIR / PIN.filename

# The real install() stages on SHARE; only libvirt and WinRM are faked.
sync.base.live_share_source = lambda: SHARE
guest_calls = []


def fake_winrm(kind, command, timeout):
    guest_calls.append(kind)
    return GUEST.run(kind, command)


class Guest:
    """What a guest call does. Pass A's is where pass B starts, as a run by
    hand during the timer's pass would."""

    def __init__(self):
        self.b = None

    def run(self, kind, command):
        if self.b is not None:
            b, self.b = self.b, None
            before = STATE.read_text() if STATE.exists() else None
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.b_exit = sync.sync(ARGS, b)
            self.b_output = out.getvalue()
            self.b_state_untouched = (STATE.read_text() if STATE.exists() else None) == before
        if not STAGED.exists():
            return 1, f"RESULT failed Cannot find path '{STAGED.name}'", ""
        return 0, f"RESULT installed smartctl {VERSION}", ""


GUEST = Guest()
sync.base.winrm = fake_winrm


class StagingHost:
    """A fake libvirt and probe over the REAL staging code (sync.install)."""

    def __init__(self):
        self.calls = []

    def domain_state(self):
        self.calls.append("domstate")
        return "running"

    def domain_id(self):
        self.calls.append("domid")
        return "7"

    def local_installer(self, pin):
        self.calls.append("fetch")
        return INSTALLER

    def probe_guest(self):
        self.calls.append("probe")
        return sync.GuestView(version=None, share=True)

    def install(self, installer, pin):
        self.calls.append("install")
        return sync.install(installer, pin)


def reset_state(data=None):
    STATE.write_text(json.dumps(data or {}))


def state():
    return json.loads(STATE.read_text())


# --- two passes that overlap --------------------------------------------------
reset_state()
a, b = StagingHost(), StagingHost()
GUEST.b = b
with contextlib.redirect_stdout(io.StringIO()):
    a_exit = sync.sync(ARGS, a)

want = {"version": VERSION, "sha256": PIN.sha256}
check("overlap: the first pass completes", a_exit, sync.OK)
check("overlap: the first pass records the install", state().get("confirmed"), want)
check("overlap: the first pass is not marked failed", state().get("failed"), None)
check("overlap: the second pass exits as a waiting state", GUEST.b_exit, sync.OK)
check("overlap: the second pass never contacts libvirt, the share or the guest",
      b.calls, [])
check("overlap: only the first pass reached the guest", guest_calls, ["cmd"])
check("overlap: the second pass leaves the state file alone", GUEST.b_state_untouched, True)
check("overlap: the second pass says why it did nothing",
      "another smartmontools-sync run is in progress on this host" in GUEST.b_output, True)
check("overlap: the first pass staged, installed, unstaged",
      (a.calls, STAGED.exists()), (["domstate", "fetch", "domid", "probe", "install"], False))

# --- the lock is released when the pass ends: the next one runs ----------------
reset_state()
guest_calls.clear()
c = StagingHost()
with contextlib.redirect_stdout(io.StringIO()):
    check("after a pass: the next one runs", sync.sync(ARGS, c), sync.OK)
check("after a pass: the next one reaches the guest", guest_calls, ["cmd"])

# --- across processes, from the command line ------------------------------------
# The test holds the lock the way a running unit would; the CLI never gets as
# far as the state file or virsh.
script = CONSOLE / "guest" / "smartmontools_sync.py"
reset_state()
before = STATE.read_text()
# Taken with flock(2) directly, not through host_lock: what is pinned is the
# contract with any other holder, whatever code it runs.
lock = pathlib.Path(os.environ["NIVUUS_SMARTMONTOOLS_SYNC_LOCK"])
lock.parent.mkdir(parents=True, exist_ok=True)
with open(lock, "a") as holder:
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for flags in ([], ["--dry-run"]):
        proc = subprocess.run([sys.executable, str(script), *flags],
                              capture_output=True, text=True, env=os.environ.copy(),
                              timeout=60)
        label = f"cli {' '.join(flags) or '(plain)'}"
        check(f"{label}: exit", proc.returncode, sync.OK)
        check(f"{label}: says another run is in progress",
              "another smartmontools-sync run is in progress on this host" in proc.stdout,
              True)
        check(f"{label}: stderr is empty", proc.stderr, "")
check("cli: no deferred pass touched the state file", STATE.read_text(), before)

# --- a lock that cannot be opened is an error, never a silent pass -------------
os.environ["NIVUUS_SMARTMONTOOLS_SYNC_LOCK"] = str(STATE / "smartmontools-sync.lock")
d = StagingHost()
try:
    sync.sync(ARGS, d)
    failures.append("unopenable lock: the pass ran anyway")
except sync.SyncError as exc:
    check("unopenable lock: the error names the lock",
          "smartmontools-sync lock" in str(exc), True)
check("unopenable lock: nothing was contacted", d.calls, [])

if failures:
    for line in failures:
        print("FAIL", line)
    sys.exit(1)
print("test_console_smartmontools_sync_lock: all checks passed")
