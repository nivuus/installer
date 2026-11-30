#!/usr/bin/env python3
"""guest/agent_sync.py: delivering desk's agent to an already provisioned guest.

The decision logic runs against a fake host (libvirt, the guest, the share)
and a REAL desk publication in a temporary directory, read by the real
console/desk_agent.py. The staging half runs for real on a temporary share.
The guest-side transaction itself is tested in test_update_agent.ps1.

Run: python3 console/tests/test_console_agent_sync.py
"""
import argparse
import configparser
import dataclasses
import hashlib
import json
import os
import pathlib
import re
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
CONSOLE = HERE.parent
sys.path.insert(0, str(CONSOLE / "guest"))
sys.path.insert(0, str(CONSOLE))

WORK = pathlib.Path(tempfile.mkdtemp(prefix="agent-sync-"))
os.environ["NIVUUS_DESK_AGENT_DIR"] = str(WORK / "desk-agent")
os.environ["NIVUUS_PACKAGES_DIR"] = str(WORK / "packages")
os.environ["NIVUUS_AGENT_SYNC_STATE"] = str(WORK / "state.json")

import agent_sync  # noqa: E402
import agent_sync_guest as guest  # noqa: E402
import desk_agent  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


def publish(content: bytes, version="1.2.11"):
    directory = WORK / "desk-agent"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "agent.exe").write_bytes(content)
    manifest = {"schema": 1, "file": "agent.exe", "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "desk_version": version}
    (directory / "agent.manifest.json").write_text(json.dumps(manifest))
    return manifest["sha256"]


def desk_installed():
    pkg = WORK / "packages" / "desk"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "nivuus-package.yaml").write_text("name: desk\n")


OLD = hashlib.sha256(b"old agent").hexdigest()


class FakeHost:
    """The three seams, with a log of what touched the guest."""

    def __init__(self, state="running", dom_id="3", view=None, update=(0, "RESULT updated x"),
                 unreachable=False, update_raises=None):
        self.state, self.dom_id, self.view = state, dom_id, view
        self.update, self.unreachable = update, unreachable
        self.update_raises = update_raises
        self.calls = []

    def domain_state(self):
        self.calls.append("domstate")
        return self.state

    def domain_id(self):
        return self.dom_id

    def probe_guest(self):
        self.calls.append("probe")
        if self.unreachable:
            raise guest.GuestUnreachable("connection refused")
        return self.view

    def share_source(self):
        return WORK / "share"

    def stage(self, published, share, with_binary=True):
        self.calls.append("stage" if with_binary else "stage-script")
        return guest.Staged(host_binary=share / "x", guest_script="G:\\s.ps1",
                            guest_binary="G:\\b.exe")

    def unstage(self, staged):
        self.calls.append("unstage")

    def run_update(self, staged, published, rollback=False):
        self.calls.append("rollback" if rollback else "update")
        if self.update_raises:
            raise self.update_raises
        return self.update


def view(sha=OLD, running=True, streaming=None, share=True):
    return guest.GuestView(sha256=sha, running=running, streaming=streaming, share=share)


def args(**kw):
    base = {"dry_run": False, "adopt": False, "retry": False, "reject": False}
    base.update(kw)
    return argparse.Namespace(**base)


def reset_state(content=None):
    path = WORK / "state.json"
    if content is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(json.dumps(content))


def state():
    return json.loads((WORK / "state.json").read_text())


# --- no desk at all: nothing to deliver, the guest is never contacted ----------
host = FakeHost(view=view())
check("no desk: exit", agent_sync.sync(args(), host), 0)
check("no desk: libvirt not even asked", host.calls, [])

# --- desk installed, manifest absent (mid-publication): deferred ---------------
desk_installed()
host = FakeHost(view=view())
check("mid-publication: exit", agent_sync.sync(args(), host), 0)
check("mid-publication: guest untouched", host.calls, [])

# --- a manifest that lies about its binary: refused, never staged ---------------
NEW = publish(b"new agent")
(WORK / "desk-agent" / "agent.exe").write_bytes(b"tampered!")
host = FakeHost(view=view())
try:
    agent_sync.sync(args(), host)
    failures.append("tampered publication: accepted")
except guest.SyncError as exc:
    check("tampered publication: the refusal names the manifest", "manifest" in str(exc)
          or "published" in str(exc), True)
check("tampered publication: guest untouched", host.calls, [])
NEW = publish(b"new agent")

# --- guest off or hibernated: deferred, the guest is not probed ------------------
reset_state()
for domstate in ("shut off", "paused"):
    host = FakeHost(state=domstate, view=view())
    check(f"{domstate}: exit", agent_sync.sync(args(), host), 0)
    check(f"{domstate}: not probed", host.calls, ["domstate"])

# --- running but WinRM not up yet (resuming): deferred ---------------------------
host = FakeHost(unreachable=True)
check("unreachable: exit", agent_sync.sync(args(), host), 0)
check("unreachable: nothing staged", "stage" in host.calls, False)

# --- the first contact gate -------------------------------------------------------
reset_state()
host = FakeHost(view=view(sha=OLD))
check("unadopted guest: exit", agent_sync.sync(args(), host), 0)
check("unadopted guest: nothing staged", "stage" in host.calls, False)

before = (WORK / "state.json").read_bytes()
host = FakeHost(view=view(sha=OLD))
check("dry run: exit", agent_sync.sync(args(dry_run=True, adopt=True), host), 0)
check("dry run: nothing staged", "stage" in host.calls, False)
check("dry run: state untouched", (WORK / "state.json").read_bytes(), before)

host = FakeHost(view=view(sha=OLD), update=(0, "step: x\nRESULT updated ok"))
check("adopt: exit", agent_sync.sync(args(adopt=True), host), 0)
check("adopt: staged, run, unstaged", host.calls[-3:], ["stage", "update", "unstage"])
check("adopt: the new binary is recorded for this boot", state()["guest"],
      {"sha256": NEW, "domain_id": "3"})
check("adopt: adopted for good", state()["adopted"], True)

# --- confirmed for this boot: the guest is not even probed -----------------------
host = FakeHost(view=view(sha=NEW))
check("cached: exit", agent_sync.sync(args(), host), 0)
check("cached: only libvirt was asked", host.calls, ["domstate"])

# --- a new boot of the guest is probed once again ---------------------------------
host = FakeHost(dom_id="4", view=view(sha=NEW))
check("new boot: exit", agent_sync.sync(args(), host), 0)
check("new boot: probed, nothing staged", host.calls, ["domstate", "probe"])
check("new boot: recorded", state()["guest"]["domain_id"], "4")

# --- the published binary there but not running: the guest script starts it -----
reset_state({"adopted": True})
host = FakeHost(view=view(sha=NEW, running=False), update=(10, "RESULT already started"))
check("not running: exit", agent_sync.sync(args(), host), 0)
check("not running: the guest script ran", "update" in host.calls, True)

# --- a new desk release on an adopted guest flows without a flag -----------------
reset_state({"adopted": True, "guest": {"sha256": OLD, "domain_id": "3"}})
host = FakeHost(view=view(sha=OLD))
check("release: exit", agent_sync.sync(args(), host), 0)
check("release: delivered", "update" in host.calls, True)

# --- a Moonlight session, or no share: deferred ------------------------------------
reset_state({"adopted": True})
host = FakeHost(view=view(sha=OLD, streaming="PID 42"))
check("streaming: exit", agent_sync.sync(args(), host), 0)
check("streaming: nothing staged", "stage" in host.calls, False)
host = FakeHost(view=view(sha=OLD, share=False))
check("no share: exit", agent_sync.sync(args(), host), 0)
check("no share: nothing staged", "stage" in host.calls, False)

# --- not provisioned yet ------------------------------------------------------------
host = FakeHost(view=view(sha=None, running=False))
check("not provisioned: exit", agent_sync.sync(args(), host), 0)
check("not provisioned: nothing staged", "stage" in host.calls, False)

# --- a rollback fails loudly ONCE, then holds until desk publishes again -----------
reset_state({"adopted": True})
host = FakeHost(view=view(sha=OLD), update=(40, "RESULT rolled-back bad"))
check("rolled back: needs a human", agent_sync.sync(args(), host), 1)
check("rolled back: held, across reboots", state()["held"]["domain_id"], None)
for dom in ("3", "9"):
    host = FakeHost(dom_id=dom, view=view(sha=OLD))
    check(f"held (boot {dom}): quiet exit", agent_sync.sync(args(), host), 0)
    check(f"held (boot {dom}): the guest is not touched", host.calls, ["domstate"])
host = FakeHost(view=view(sha=OLD))
agent_sync.sync(args(retry=True), host)
check("--retry: tried again", "update" in host.calls, True)

reset_state({"adopted": True, "held": {"sha256": NEW, "domain_id": None,
                                        "outcome": "rolled-back", "detail": "x"}})
NEWER = publish(b"newer agent", "1.2.12")
host = FakeHost(view=view(sha=OLD))
check("a newer release after a hold: exit", agent_sync.sync(args(), host), 0)
check("a newer release after a hold: delivered", "update" in host.calls, True)
check("a newer release after a hold: hold cleared", "held" in state(), False)

# --- a refusal holds for this boot only ---------------------------------------------
reset_state({"adopted": True})
host = FakeHost(view=view(sha=OLD), update=(30, "RESULT refused share copy"))
check("refused: needs a human", agent_sync.sync(args(), host), 1)
host = FakeHost(view=view(sha=OLD))
agent_sync.sync(args(), host)
check("refused: same boot, held", "probe" in host.calls, False)
host = FakeHost(dom_id="5", view=view(sha=OLD))
agent_sync.sync(args(), host)
check("refused: next boot, tried again", "update" in host.calls, True)

# --- rollback failed, and an exit code the script never uses --------------------------
for code in (50, 3, 1):
    reset_state({"adopted": True})
    host = FakeHost(view=view(sha=OLD), update=(code, "RESULT whatever"))
    check(f"guest exit {code}: needs a human", agent_sync.sync(args(), host), 1)
    check(f"guest exit {code}: staged copy removed anyway", host.calls[-1], "unstage")
    host = FakeHost(view=view(sha=OLD))
    check(f"guest exit {code}: the next tick is quiet", agent_sync.sync(args(), host), 0)
    check(f"guest exit {code}: the next tick leaves the guest alone", host.calls, ["domstate"])
    host = FakeHost(dom_id="8", view=view(sha=OLD))
    agent_sync.sync(args(), host)
    check(f"guest exit {code}: the next boot tries again", "update" in host.calls, True)

# --- a guest call that never answers: held for this boot, the error raised ----------
reset_state({"adopted": True})
host = FakeHost(view=view(sha=OLD), update_raises=guest.SyncError("no answer in 900 s"))
try:
    agent_sync.sync(args(), host)
    failures.append("timeout: swallowed")
except guest.SyncError:
    pass
check("timeout: staged copy removed anyway", host.calls[-1], "unstage")
check("timeout: held for this boot", state()["held"]["domain_id"], "3")

# --- waiting states are logged once, not at every tick --------------------------------
reset_state({"adopted": True})
lines = []
saved_log = agent_sync.log
agent_sync.log = lambda level, message: lines.append(message)
for _ in range(3):
    agent_sync.sync(args(), FakeHost(state="shut off"))
check("hibernated guest: one line for three ticks", len(lines), 1)
agent_sync.sync(args(), FakeHost(state="running", view=view(sha=OLD), unreachable=True))
check("a new waiting state is logged", len(lines), 2)
agent_sync.sync(args(), FakeHost(state="shut off"))
check("back to the first one: logged again", len(lines), 3)
agent_sync.log = saved_log

# --- the operator rejects a delivered binary --------------------------------------------
reset_state({"adopted": True, "guest": {"sha256": NEWER, "domain_id": "3"}})
host = FakeHost(view=view(sha=NEWER), update=(40, "RESULT rolled-back ok"))
check("reject: exit", agent_sync.sync(args(reject=True), host), 0)
check("reject: only the script is staged, then rolled back",
      host.calls[-3:], ["stage-script", "rollback", "unstage"])
check("reject: held for good", (state()["held"]["sha256"], state()["held"]["domain_id"]),
      (NEWER, None))
check("reject: the confirmation is forgotten", "guest" in state(), False)
host = FakeHost(dom_id="12", view=view(sha=OLD))
agent_sync.sync(args(), host)
check("reject: the next boot does not push it again", "update" in host.calls, False)
host = FakeHost(state="shut off")
check("reject while the guest is off: needs a human", agent_sync.sync(args(reject=True), host), 1)
check("reject while the guest is off: still held", state()["held"]["sha256"], NEWER)
host = FakeHost(view=view(sha=OLD))
check("reject when the guest runs another binary: exit", agent_sync.sync(args(reject=True), host), 0)
check("reject when the guest runs another binary: no rollback", "rollback" in host.calls, False)

# --- the staging half, for real ------------------------------------------------------------
published = desk_agent.published_agent()
share = WORK / "share"
share.mkdir()
staged = guest.stage(published, share)
check("stage: the binary sits under the dot directory",
      staged.host_binary, share / ".nivuus-agent" / f"agent-{NEWER}.exe")
check("stage: same bytes", staged.host_binary.read_bytes(), b"newer agent")
check("stage: the guest script beside it",
      (share / ".nivuus-agent" / "update-agent.ps1").read_bytes(),
      (CONSOLE / "guest" / "update-agent.ps1").read_bytes())
check("stage: directory mode", (share / ".nivuus-agent").stat().st_mode & 0o777, 0o750)
check("stage: guest paths", (staged.guest_script, staged.guest_binary),
      ("G:\\.nivuus-agent\\update-agent.ps1", f"G:\\.nivuus-agent\\agent-{NEWER}.exe"))
command = guest.update_command(staged, published)
check("command: runs the staged script with the manifest's digest",
      command, ('powershell -NoProfile -ExecutionPolicy Bypass -File '
                '"G:\\.nivuus-agent\\update-agent.ps1" '
                f'-Sha256 {NEWER} -DeskVersion 1.2.12 '
                f'-Source "G:\\.nivuus-agent\\agent-{NEWER}.exe"'))
check("command: the rollback names no source",
      guest.update_command(staged, published, rollback=True).endswith(
          "-DeskVersion 1.2.12 -Rollback"), True)
guest.unstage(staged)
check("unstage: the binary is gone", staged.host_binary.exists(), False)
try:
    guest.update_command(staged, dataclasses.replace(published, desk_version="1 & del"))
    failures.append("command: a version with shell syntax was accepted")
except guest.SyncError:
    pass

# --- the live share is read from the domain, by tag ------------------------------------------
xml = ("<domain><devices><filesystem><source dir='/media/data/Games'/>"
       "<target dir='Games'/></filesystem><filesystem>"
       "<source dir='/srv/console'/><target dir='Console'/></filesystem>"
       "</devices></domain>")
check("share: by tag", guest.console_share_source(xml), pathlib.Path("/srv/console"))
try:
    guest.console_share_source("<domain><devices/></domain>")
    failures.append("share: a domain without the share was accepted")
except guest.SyncError:
    pass

# --- the probe's answer -------------------------------------------------------------------------
check("probe parse", guest.parse_probe('{"sha256":"ab","running":true,"streaming":null,"share":true}'),
      guest.GuestView("ab", True, None, True))

# --- the production seams, through a fake winrm_exec.py and a fake virsh ---------------
# Same approach as nivuus/desk's test_desk_vm.py: the subprocess is real, the
# guest and libvirt are not.
fakes = WORK / "fakes"
fakes.mkdir()
fake_winrm = fakes / "winrm_exec.py"
fake_winrm.write_text(
    "import json, os, sys, time\n"
    "open(os.environ['FAKE_LOG'], 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
    "time.sleep(float(os.environ.get('FAKE_SLEEP', '0')))\n"
    "sys.stdout.write(os.environ.get('FAKE_OUT', ''))\n"
    "sys.stderr.write(os.environ.get('FAKE_ERR', ''))\n"
    "sys.exit(int(os.environ.get('FAKE_EXIT', '0')))\n")
fake_virsh = fakes / "virsh"
fake_virsh.write_text("#!/bin/sh\n"
                      "case \"$1\" in\n"
                      "  domstate) echo \"$FAKE_DOMSTATE\";;\n"
                      "  domid) echo \"$FAKE_DOMID\";;\n"
                      "  *) exit 1;;\n"
                      "esac\n")
fake_virsh.chmod(0o755)
os.environ["PATH"] = f"{fakes}{os.pathsep}{os.environ['PATH']}"
os.environ["FAKE_LOG"] = str(fakes / "log")
guest.WINRM_EXEC = fake_winrm

os.environ.update(FAKE_DOMSTATE="shut off", FAKE_DOMID="-")
check("virsh: the state, first line", guest.domain_state(), "shut off")
try:
    guest.domain_id()
    failures.append("virsh: a non-numeric domid was accepted")
except guest.SyncError:
    pass
os.environ["FAKE_DOMID"] = "17"
check("virsh: domid", guest.domain_id(), "17")

os.environ.update(FAKE_EXIT="0", FAKE_OUT='{"sha256":null,"running":false,"streaming":null,"share":false}')
check("probe through the client", guest.probe_guest(), guest.GuestView(None, False, None, False))
check("probe: run as PowerShell", json.loads((fakes / "log").read_text().splitlines()[-1])[0], "ps")
for code, kind in ((69, guest.GuestUnreachable), (77, guest.SyncError), (76, guest.SyncError),
                   (1, guest.SyncError)):
    os.environ.update(FAKE_EXIT=str(code), FAKE_ERR=f"error {code}")
    try:
        guest.probe_guest()
        failures.append(f"winrm exit {code}: accepted")
    except kind as exc:
        check(f"winrm exit {code}: {kind.__name__}", type(exc), kind)
os.environ.update(FAKE_EXIT="40", FAKE_OUT="step: x\r\nRESULT rolled-back y", FAKE_ERR="")
code, output = guest.run_update(staged, published)
check("update: the script's exit code passes through", code, 40)
check("update: run through cmd", json.loads((fakes / "log").read_text().splitlines()[-1])[0], "cmd")
check("update: the output reaches the caller", output.splitlines()[-1], "RESULT rolled-back y")
os.environ.update(FAKE_EXIT="0", FAKE_SLEEP="3")
saved_timeout = guest.PROBE_TIMEOUT_S
guest.PROBE_TIMEOUT_S = 0.5
try:
    guest.probe_guest()
    failures.append("winrm timeout: accepted")
except guest.SyncError as exc:
    check("winrm timeout: named", "did not answer" in str(exc), True)
guest.PROBE_TIMEOUT_S = saved_timeout
os.environ["FAKE_SLEEP"] = "0"

# --- update-agent.ps1 must parse identically under Windows PowerShell 5.1 ------------------
# 5.1 reads a BOM-less file in the ANSI code page: any non-ASCII byte would be
# read differently there than by pwsh in the tests.
raw = (CONSOLE / "guest" / "update-agent.ps1").read_bytes()
check("update-agent.ps1 is pure ASCII", all(b < 0x80 for b in raw), True)

# --- constants pinned against the files that own them ---------------------------------------------
shares_ps1 = (CONSOLE / "guest" / "provision" / "35-shares.ps1").read_text(encoding="utf-8")
check("share letter is the one 35-shares.ps1 mounts the Console tag on",
      bool(re.search(rf"Tag = '{guest.SHARE_TAG}';\s+Letter = '{guest.SHARE_LETTER}'",
                     shares_ps1)), True)
import domain  # noqa: E402  (jinja2: run with the console test venv)
check("share tag and letter are domain.py's", [
    (s["tag"], s["letter"]) for s in domain.SHARES if s["tag"] == guest.SHARE_TAG],
    [(guest.SHARE_TAG, guest.SHARE_LETTER)])
agent_ps1 = (CONSOLE / "guest" / "provision" / "40-agent.ps1").read_text(encoding="utf-8")
check("the guest path is the one 40-agent.ps1 installs to",
      "$AgentDir = 'C:\\nivuus\\agent'" in agent_ps1 and
      guest.GUEST_AGENT_EXE == "C:\\nivuus\\agent\\agent.exe", True)
update_ps1 = (CONSOLE / "guest" / "update-agent.ps1").read_text(encoding="utf-8")
check("update-agent.ps1 restarts the task 40-agent.ps1 registers",
      "$TaskName = 'guacamole-agent'" in agent_ps1 and
      "[string]$TaskName = 'guacamole-agent'" in update_ps1, True)
for word, code in (("updated", agent_sync.GUEST_UPDATED), ("already", agent_sync.GUEST_ALREADY),
                   ("deferred", agent_sync.GUEST_DEFERRED), ("refused", agent_sync.GUEST_REFUSED),
                   ("rolled-back", agent_sync.GUEST_ROLLED_BACK)):
    check(f"exit code {code} is the one update-agent.ps1 gives '{word}'",
          f"Finish {code} '{word}'" in update_ps1, True)

units = CONSOLE / "host" / "systemd"
path_unit = configparser.ConfigParser(strict=False)
path_unit.read(units / "nivuus-guest-agent-sync.path")
check("the path unit watches desk's manifest",
      path_unit["Path"]["PathChanged"],
      f"{desk_agent.DESK_AGENT_DIR}/{desk_agent.MANIFEST_NAME}")
service = configparser.ConfigParser(strict=False)
service.read(units / "nivuus-guest-agent-sync.service")
check("the service runs agent_sync.py in place",
      service["Service"]["ExecStart"],
      "/usr/bin/python3 /opt/nivuus-packages/console/guest/agent_sync.py")

if failures:
    for line in failures:
        print("FAIL", line)
    sys.exit(1)
print("test_console_agent_sync: all checks passed")
