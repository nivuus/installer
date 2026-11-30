#!/usr/bin/env python3
"""guest/smartmontools_sync.py: a provisioned guest gets the pinned smartctl.

The decision logic runs against a fake host (libvirt, the payload, the
guest). The command lines and units are checked as text. The guest-side
script, provision/assets/smartmontools.ps1, is tested under pwsh in
test_smartmontools.ps1.

Run: python3 console/tests/test_console_smartmontools_sync.py
"""
import argparse
import configparser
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
sys.path.insert(0, str(CONSOLE / "hooks"))

WORK = pathlib.Path(tempfile.mkdtemp(prefix="smartmontools-sync-"))
os.environ["NIVUUS_SMARTMONTOOLS_STATE"] = str(WORK / "state.json")
# Never the host's /run/nivuus (see test_console_smartmontools_sync_lock.py).
os.environ["NIVUUS_SMARTMONTOOLS_SYNC_LOCK"] = str(WORK / "run" / "smartmontools-sync.lock")

import agent_sync_guest  # noqa: E402
import guest_steps  # noqa: E402
import payload  # noqa: E402
import pinned_installers  # noqa: E402
import smartmontools_sync as sync  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


PIN = pinned_installers.pin("smartmontools")
VERSION = sync.pinned_version(PIN)
ARGS = argparse.Namespace(dry_run=False)
DRY = argparse.Namespace(dry_run=True)


class FakeHost:
    def __init__(self, state="running", dom_id="7", version=None, share=True,
                 unreachable=False, install=(0, "RESULT installed ok"),
                 fetch_error=None):
        self.state, self.dom_id = state, dom_id
        self.view = sync.GuestView(version=version, share=share)
        self.unreachable = unreachable
        self.install_result = install
        self.fetch_error = fetch_error
        self.calls = []

    def domain_state(self):
        self.calls.append("domstate")
        return self.state

    def domain_id(self):
        return self.dom_id

    def local_installer(self, pin):
        self.calls.append("fetch")
        if self.fetch_error:
            raise sync.SyncError(self.fetch_error)
        return pathlib.Path("/payload/smartmontools") / pin.filename

    def probe_guest(self):
        self.calls.append("probe")
        if self.unreachable:
            raise sync.GuestUnreachable("cannot reach guest")
        return self.view

    def install(self, installer, pin):
        self.calls.append(("install", installer.name, pin.sha256))
        return self.install_result


def fresh():
    pathlib.Path(os.environ["NIVUUS_SMARTMONTOOLS_STATE"]).unlink(missing_ok=True)


def state():
    try:
        return json.loads(pathlib.Path(os.environ["NIVUUS_SMARTMONTOOLS_STATE"]).read_text())
    except FileNotFoundError:
        return {}


# --- the pin --------------------------------------------------------------- #
check("smartmontools is pinned", PIN.subdir, "smartmontools")
check("its version reads from the file name", VERSION, pinned_installers.SMARTMONTOOLS_VERSION)
check("the pin is the official GitHub release",
      PIN.url.startswith("https://github.com/smartmontools/smartmontools/releases/download/"),
      True)
check("the pinned file is a Windows installer", PIN.filename.endswith(".win32-setup.exe"), True)
check("the payload requires it",
      any(sub == "smartmontools" for sub, _g, _d in payload.REQUIRED_BINARIES), True)
check("the stage's asset is a required staged file",
      "provision/assets/smartmontools.ps1" in (CONSOLE / "guest/payload.py").read_text(), True)

# --- an off guest is deferred, without fetching or probing ----------------- #
fresh()
h = FakeHost(state="shut off")
check("off: exit", sync.sync(ARGS, h), sync.OK)
check("off: neither fetched nor probed", h.calls, ["domstate"])
check("off: the waiting state is remembered", state().get("notice"), "off:shut off")

# --- absent in the guest: installed, and recorded -------------------------- #
fresh()
h = FakeHost(version=None)
check("absent: exit", sync.sync(ARGS, h), sync.OK)
check("absent: installs the pinned file with its digest",
      ("install", PIN.filename, PIN.sha256) in h.calls, True)
check("absent: confirmed for this pin", state().get("confirmed"),
      {"version": VERSION, "sha256": PIN.sha256})

# --- confirmed: no guest, no libvirt -------------------------------------- #
h = FakeHost()
check("confirmed: exit", sync.sync(ARGS, h), sync.OK)
check("confirmed: nothing contacted", h.calls, [])

# --- a pin bump is not covered by an older confirmation -------------------- #
pathlib.Path(os.environ["NIVUUS_SMARTMONTOOLS_STATE"]).write_text(
    json.dumps({"confirmed": {"version": "7.4", "sha256": "old"}}))
h = FakeHost(version="7.4")
check("bump: exit", sync.sync(ARGS, h), sync.OK)
check("bump: the older version is replaced",
      any(isinstance(c, tuple) and c[0] == "install" for c in h.calls), True)

# --- already there: recorded without installing ---------------------------- #
fresh()
h = FakeHost(version=VERSION)
check("present: exit", sync.sync(ARGS, h), sync.OK)
check("present: no install", any(isinstance(c, tuple) for c in h.calls), False)
check("present: confirmed", state().get("confirmed", {}).get("version"), VERSION)

# --- unreachable or no share: deferred, nothing installed ------------------ #
fresh()
h = FakeHost(unreachable=True)
check("unreachable: exit", sync.sync(ARGS, h), sync.OK)
check("unreachable: not confirmed", "confirmed" in state(), False)
fresh()
h = FakeHost(share=False)
check("no share: exit", sync.sync(ARGS, h), sync.OK)
check("no share: no install", any(isinstance(c, tuple) for c in h.calls), False)
check("no share: remembered", state().get("notice"), "noshare:7")

# --- dry run: says, changes nothing --------------------------------------- #
fresh()
h = FakeHost()
check("dry run: exit", sync.sync(DRY, h), sync.OK)
check("dry run: no install", any(isinstance(c, tuple) for c in h.calls), False)
check("dry run: no state written", state(), {})

# --- a failed install needs a human, and waits for the next boot ----------- #
fresh()
h = FakeHost(install=(50, "step: x\nRESULT failed the installer exited 2"))
check("failed: exit", sync.sync(ARGS, h), sync.NEEDS_HUMAN)
check("failed: held for this domain id", state().get("failed", {}).get("domain_id"), "7")
h = FakeHost()
check("failed, same boot: still needs a human", sync.sync(ARGS, h), sync.NEEDS_HUMAN)
check("failed, same boot: not retried", "probe" in h.calls, False)
h = FakeHost(dom_id="8")
check("failed, next boot: retried", sync.sync(ARGS, h), sync.OK)
check("failed, next boot: the failure is cleared", state().get("failed"), None)

# --- a pin that cannot be obtained is an error ----------------------------- #
fresh()
h = FakeHost(fetch_error="smartmontools has sha256 x, but this package pins y")
try:
    sync.sync(ARGS, h)
    failures.append("a refused pin was not raised")
except sync.SyncError as exc:
    check("refused pin: named", "pins" in str(exc), True)
check("refused pin: guest never probed", "probe" in h.calls, False)

# --- the guest command line and probe -------------------------------------- #
line = sync.install_command(PIN.filename, PIN)
check("command runs the staged asset",
      f'-File "G:\\{sync.STAGING_DIR}\\smartmontools.ps1"' in line, True)
check("command passes the staged installer",
      f'-Installer "G:\\{sync.STAGING_DIR}\\{PIN.filename}"' in line, True)
check("command passes version and digest",
      f"-Version {VERSION} -Sha256 {PIN.sha256}" in line, True)
check("the staged asset is the one provisioning runs",
      sync.ASSET, CONSOLE / "guest/provision/assets/smartmontools.ps1")
check("probe parse", sync.parse_probe('{"version":"7.5","share":true}'),
      sync.GuestView(version="7.5", share=True))
check("probe parse, absent", sync.parse_probe('{"version":null,"share":false}').version, None)
try:
    sync.parse_probe("garbage")
    failures.append("an unreadable probe answer was accepted")
except sync.SyncError:
    pass
check("probe reads smartctl's own version line",
      "--version" in sync.PROBE_PS and "^smartctl (\\S+) " in sync.PROBE_PS, True)
check("probe looks at the share letter", "Test-Path 'G:\\'" in sync.PROBE_PS, True)
check("same share letter as agent_sync", sync.base.SHARE_LETTER, agent_sync_guest.SHARE_LETTER)

# --- the units, and their wiring ------------------------------------------- #
units = CONSOLE / "host/systemd"
svc = configparser.ConfigParser(strict=False, interpolation=None)
svc.read(units / "nivuus-guest-smartmontools.service")
check("service runs the module in place", svc["Service"]["ExecStart"],
      "/usr/bin/python3 /opt/nivuus-packages/console/guest/smartmontools_sync.py")
check("service is a oneshot", svc["Service"]["Type"], "oneshot")
check("service has no [Install]", svc.has_section("Install"), False)
# The same sandbox as agent-sync and share-heal (installer PR #76), and no
# ReadWritePaths needed: ProtectSystem=full leaves /var/lib and /media
# writable, which is where the installer, the state and the share live.
for key, want in {"NoNewPrivileges": "yes", "ProtectSystem": "full",
                  "ProtectHome": "read-only", "PrivateTmp": "yes",
                  "PrivateDevices": "yes", "RestrictNamespaces": "yes",
                  "RestrictAddressFamilies": "AF_UNIX AF_NETLINK AF_INET AF_INET6",
                  "SystemCallArchitectures": "native"}.items():
    check(f"service sandbox {key}", svc["Service"].get(key), want)
check("service keeps W^X off for pywinrm's cffi",
      "MemoryDenyWriteExecute" in svc["Service"], False)
for written in ("/var/lib/nivuus/guest/payload", sync.STATE_DEFAULT):
    check(f"{written} is outside ProtectSystem=full's read-only trees",
          written.startswith(("/usr", "/boot", "/etc")), False)

# --- staging: a temporary file beside the target, leftovers swept ---------- #
with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    share = root / "Console"
    share.mkdir()
    installer = root / PIN.filename
    installer.write_bytes(b"installer")
    (share / sync.STAGING_DIR).mkdir()
    (share / sync.STAGING_DIR / ".tmp-leftover").write_bytes(b"torn")
    placed, seen = [], {}
    real_place = sync.base._place

    def spy_place(source, dest):
        placed.append(dest)
        real_place(source, dest)

    def fake_winrm(kind, command, timeout):
        staging = share / sync.STAGING_DIR
        seen["files"] = sorted(p.name for p in staging.iterdir())
        return 0, "RESULT installed ok", ""

    saved = (sync.base.live_share_source, sync.base._place, sync.base.winrm)
    sync.base.live_share_source = lambda: share
    sync.base._place = spy_place
    sync.base.winrm = fake_winrm
    try:
        code, out = sync.install(installer, PIN)
    finally:
        sync.base.live_share_source, sync.base._place, sync.base.winrm = saved
    check("install: guest result passed through", (code, out), (0, "RESULT installed ok"))
    check("install: both files placed through the temp-then-rename helper",
          [p.name for p in placed], [PIN.filename, "smartmontools.ps1"])
    check("install: the guest saw both files and no leftover",
          seen.get("files"), sorted([PIN.filename, "smartmontools.ps1"]))
    check("install: the installer is unstaged afterwards",
          (share / sync.STAGING_DIR / PIN.filename).exists(), False)
timer = configparser.ConfigParser(strict=False, interpolation=None)
timer.read(units / "nivuus-guest-smartmontools.timer")
check("timer wanted by timers.target", timer["Install"]["WantedBy"], "timers.target")
import activate  # noqa: E402
import install  # noqa: E402
check("activate arms the timer", activate.WANTS.get("nivuus-guest-smartmontools.timer"),
      "timers.target.wants")
check("install places both units",
      {"nivuus-guest-smartmontools.service", "nivuus-guest-smartmontools.timer"}
      <= set(install.UNITS), True)
check("the driver is declared outside the image fingerprint",
      "smartmontools_sync.py" in guest_steps.BUILD_INPUT_EXCLUDED, True)

# --- from the command line, on a host without libvirt's client -------------------
# The first host call of a pass is `virsh domstate`: a missing virsh must end on
# the journal line naming it, exit 1, never on a traceback.
no_tools = WORK / "no-tools"
no_tools.mkdir()
proc = subprocess.run([sys.executable, str(CONSOLE / "guest" / "smartmontools_sync.py")],
                      capture_output=True, text=True, timeout=60,
                      env={**os.environ, "PATH": str(no_tools),
                           "NIVUUS_SMARTMONTOOLS_STATE": str(WORK / "cli-state.json")})
check("cli without virsh: exit", proc.returncode, sync.NEEDS_HUMAN)
check("cli without virsh: nothing on stderr (no traceback)", proc.stderr, "")
check("cli without virsh: the journal line names virsh and the cause", proc.stdout,
      "<3>smartmontools-sync: virsh domstate Windows failed: virsh is not installed on "
      "this host (not found on PATH)\n")

if failures:
    print("FAIL")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print("OK")
