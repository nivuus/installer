#!/usr/bin/env python3
"""guest/share_heal.py: the virtio-fs shares come back after every wake.

The decision logic runs against a fake host (libvirt and the guest). The
production seams run for real through a fake winrm_exec.py and a fake virsh.
share-heal.ps1 itself is tested under pwsh in test_share_heal.ps1.

Run: python3 console/tests/test_console_share_heal.py
"""
import argparse
import base64
import configparser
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

WORK = pathlib.Path(tempfile.mkdtemp(prefix="share-heal-"))
os.environ["NIVUUS_SHARE_HEAL_STATE"] = str(WORK / "state.json")

import agent_sync_guest  # noqa: E402
import domain  # noqa: E402  (jinja2: run with the console test venv)
import share_heal  # noqa: E402
import share_heal_guest as guest  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


SHARES = [guest.Share("Downloads", "E"), guest.Share("Games", "F"),
          guest.Share("Console", "G"), guest.Share("ConsoleSave", "H")]


def view(tag, ok=True, service="Running", error=None, restart_error=None):
    return guest.ShareView(tag=tag, ok=ok, error=error if not ok else None,
                           service=service, restart_error=restart_error)


def healthy():
    return [view(s.tag) for s in SHARES]


class FakeHost:
    def __init__(self, state="running", dom_id="7", views=None, after=None,
                 unreachable=False):
        self.state, self.dom_id = state, dom_id
        self.views = views if views is not None else healthy()
        self.after = after
        self.unreachable = unreachable
        self.calls = []

    def domain_state(self):
        return self.state

    def domain_id(self):
        return self.dom_id

    def shares(self):
        return SHARES

    def probe(self, shares):
        self.calls.append("probe")
        if self.unreachable:
            raise guest.GuestUnreachable("connection refused")
        return self.views

    def repair(self, shares, tags):
        self.calls.append(("restart", tuple(tags)))
        return self.after if self.after is not None else healthy()


def reset():
    pathlib.Path(os.environ["NIVUUS_SHARE_HEAL_STATE"]).unlink(missing_ok=True)


def args(dry_run=False):
    return argparse.Namespace(dry_run=dry_run)


clock = [1000.0]


def now():
    return clock[0]


def run(host, dry_run=False):
    return share_heal.heal(args(dry_run), host=host, now=now)


# --- the 2026-11-30 resume: G: dead, its service Running -> that service only ----------------
reset()
dead_g = healthy()
dead_g[2] = view("Console", ok=False, error="Could not find a part of the path 'G:\\'.")
host = FakeHost(views=dead_g)
check("resume: exit 0 once restored", run(host), 0)
check("resume: only the dead share's service is restarted",
      host.calls, ["probe", ("restart", ("Console",))])

# --- every share dead (a real resume kills all four) -------------------------------------
reset()
host = FakeHost(dom_id="8", views=[view(s.tag, ok=False, error="gone") for s in SHARES])
check("all dead: exit 0 once restored", run(host), 0)
check("all dead: all four restarted",
      host.calls[-1], ("restart", ("Downloads", "Games", "Console", "ConsoleSave")))

# --- healthy shares are never restarted (open handles: a game on F:, a save on H:) ------
reset()
host = FakeHost(dom_id="9")
check("healthy: exit 0", run(host), 0)
check("healthy: probed, nothing restarted", host.calls, ["probe"])

# --- the same boot of the guest is not probed again before RECHECK_S ----------------------
check("same domain id within RECHECK_S: no guest contact",
      (run(host), host.calls), (0, ["probe"]))
clock[0] += share_heal.RECHECK_S + 1
run(host)
check("after RECHECK_S: probed again (C6, losses not tied to a wake)",
      host.calls, ["probe", "probe"])
host.dom_id = "10"
run(host)
check("a new domain id (every resume) is probed at once", host.calls.count("probe"), 3)

# --- a share still dead after its restart is a failure, named, retried later ------------
reset()
dead_f = healthy()
dead_f[1] = view("Games", ok=False, error="gone")
still = healthy()
still[1] = view("Games", ok=False, error="gone", service="Stopped",
                restart_error="Cannot start service NivuusShare_Games")
host = FakeHost(dom_id="11", views=dead_f, after=still)
check("still dead: exit 1", run(host), 1)
state = json.loads(pathlib.Path(os.environ["NIVUUS_SHARE_HEAL_STATE"]).read_text())
check("still dead: recorded", state["failed"], ["Games"])
check("still dead: not hammered within RECHECK_S, but the unit stays failed",
      (run(host), len(host.calls)), (1, 2))
clock[0] += share_heal.RECHECK_S + 1
host.views = healthy()
check("still dead: retried after RECHECK_S, then healthy", run(host), 0)
state = json.loads(pathlib.Path(os.environ["NIVUUS_SHARE_HEAL_STATE"]).read_text())
check("healthy again: the failure is cleared", state["failed"], None)

# --- the guest leaves mid-repair (hibernated): deferred, looked at again next tick --------
reset()


class LeavingHost(FakeHost):
    def repair(self, shares, tags):
        self.calls.append(("restart", tuple(tags)))
        raise guest.GuestUnreachable("connection refused")


host = LeavingHost(dom_id="15", views=dead_g)
check("gone mid-repair: deferred, exit 0", run(host), 0)
check("gone mid-repair: probed again at the next tick", (run(host), host.calls.count("probe")),
      (0, 2))

# --- no service to restart: named, never invented ----------------------------------------
reset()
orphan = healthy()
orphan[3] = view("ConsoleSave", ok=False, error="gone", service=None)
host = FakeHost(dom_id="12", views=orphan)
check("no service: exit 1", run(host), 1)
check("no service: nothing restarted", host.calls, ["probe"])

# --- the guest off, or WinRM not up yet: no restart, exit 0 -------------------------------
reset()
host = FakeHost(state="shut off")
check("off: exit 0, no contact", (run(host), host.calls), (0, []))
host = FakeHost(dom_id="13", unreachable=True)
check("unreachable: deferred, exit 0", run(host), 0)
check("unreachable: tried again at the next tick", (run(host), host.calls.count("probe")), (0, 2))

# --- dry run: says, does not restart ------------------------------------------------------
reset()
host = FakeHost(dom_id="14", views=dead_g)
check("dry run: exit 0", run(host, dry_run=True), 0)
check("dry run: nothing restarted", host.calls, ["probe"])

# --- the shares come from domain.py's table, filtered by the LIVE domain -------------------
xml = ("<domain><devices>"
       "<filesystem><source dir='/media/data/Games'/><target dir='Games'/></filesystem>"
       "<filesystem><source dir='/media/data/Console'/><target dir='Console'/></filesystem>"
       "</devices></domain>")
check("declared: only the tags the domain carries, letters from domain.SHARES",
      guest.declared_shares(xml, domain.SHARES),
      [guest.Share("Games", "F"), guest.Share("Console", "G")])
xml_bad = xml.replace("Games'/>", "Ga;mes'/>")
try:
    guest.declared_shares(xml_bad, [{"tag": "Ga;mes", "letter": "F"}])
    failures.append("declared: a tag with shell syntax was accepted")
except guest.SyncError:
    pass
shares_ps1 = (CONSOLE / "guest" / "provision" / "35-shares.ps1").read_text(encoding="utf-8")
for s in domain.SHARES:
    check(f"35-shares.ps1 mounts {s['tag']} on {s['letter']}: as domain.SHARES says",
          bool(re.search(rf"Tag = '{s['tag']}';\s+Letter = '{s['letter']}'", shares_ps1)), True)
check("service name is the one 35-shares.ps1 creates",
      '$name = "NivuusShare_$($s.Tag)"' in shares_ps1 and guest.SERVICE_PREFIX == "NivuusShare_", True)

# --- the command fits one cmd.exe line, and says what it restarts --------------------------
all_shares = [guest.Share(s["tag"], s["letter"]) for s in domain.SHARES]
cmd = guest.command(all_shares, [s.tag for s in all_shares])
line = "powershell -encodedcommand " + base64.b64encode(
    (guest._PREAMBLE + cmd).encode("utf-16-le")).decode()
check("command: fits cmd.exe's 8191 characters with every share restarted",
      len(line) <= guest.CMD_LINE_MAX, True)
check("command: the spec", "-Spec 'Downloads=E:\\;Games=F:\\;Console=G:\\;ConsoleSave=H:\\'" in cmd, True)
check("command: the restart list", "-Restart @('Downloads','Games','Console','ConsoleSave')" in cmd, True)
check("command: a probe restarts nothing", "-Restart @()" in guest.command(all_shares), True)
raw = (CONSOLE / "guest" / "share-heal.ps1").read_bytes()
check("share-heal.ps1 is pure ASCII (5.1 reads BOM-less files as ANSI)",
      all(b < 0x80 for b in raw), True)

# --- the guest's answer ----------------------------------------------------------------------
one = '{"tag":"Console","ok":false,"error":"x","service":"Running","restart_error":null}'
check("parse: a one-element answer unwrapped by 5.1", guest.parse_views(one),
      [guest.ShareView("Console", False, "x", "Running", None)])
check("parse: an array", len(guest.parse_views(f"[{one},{one}]")), 2)
try:
    guest.parse_views("not json")
    failures.append("parse: garbage accepted")
except guest.SyncError:
    pass

# --- the production seams, through a fake winrm_exec.py and a fake virsh ---------------------
fakes = WORK / "fakes"
fakes.mkdir()
fake_winrm = fakes / "winrm_exec.py"
fake_winrm.write_text(
    "import json, os, sys\n"
    "open(os.environ['FAKE_LOG'], 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
    "sys.stdout.write(os.environ.get('FAKE_OUT', ''))\n"
    "sys.stderr.write(os.environ.get('FAKE_ERR', ''))\n"
    "sys.exit(int(os.environ.get('FAKE_EXIT', '0')))\n")
fake_virsh = fakes / "virsh"
fake_virsh.write_text("#!/bin/sh\n"
                      "case \"$1\" in\n"
                      "  dumpxml) cat \"$FAKE_XML\";;\n"
                      "  *) exit 1;;\n"
                      "esac\n")
fake_virsh.chmod(0o755)
(fakes / "dom.xml").write_text(xml)
os.environ["PATH"] = f"{fakes}{os.pathsep}{os.environ['PATH']}"
os.environ.update(FAKE_LOG=str(fakes / "log"), FAKE_XML=str(fakes / "dom.xml"))
agent_sync_guest.WINRM_EXEC = fake_winrm

check("live shares: read from virsh dumpxml", guest.live_shares(),
      [guest.Share("Games", "F"), guest.Share("Console", "G")])
os.environ.update(FAKE_EXIT="0", FAKE_OUT=f"[{one}]")
check("probe through the client", guest.probe(SHARES)[0].tag, "Console")
sent = json.loads((fakes / "log").read_text().splitlines()[-1])
check("probe: run as PowerShell", sent[0], "ps")
check("probe: restarts nothing", "-Restart @()" in sent[1], True)
guest.repair(SHARES, ["Console"])
sent = json.loads((fakes / "log").read_text().splitlines()[-1])
check("repair: names the service to restart", "-Restart @('Console')" in sent[1], True)
for code, kind in ((69, guest.GuestUnreachable), (77, guest.SyncError), (1, guest.SyncError)):
    os.environ.update(FAKE_EXIT=str(code), FAKE_ERR=f"error {code}")
    try:
        guest.probe(SHARES)
        failures.append(f"winrm exit {code}: accepted")
    except kind as exc:
        check(f"winrm exit {code}: {kind.__name__}", type(exc), kind)

# --- the units ----------------------------------------------------------------------------------
units = CONSOLE / "host" / "systemd"
service = configparser.ConfigParser(strict=False)
service.read(units / "nivuus-guest-share-heal.service")
check("the service runs share_heal.py in place", service["Service"]["ExecStart"],
      "/usr/bin/python3 /opt/nivuus-packages/console/guest/share_heal.py")
timer = configparser.ConfigParser(strict=False)
timer.read(units / "nivuus-guest-share-heal.timer")
check("the timer is not coalesced to systemd's 1 min default accuracy",
      timer["Timer"]["AccuracySec"], "5s")

if failures:
    for line in failures:
        print("FAIL", line)
    sys.exit(1)
print("test_console_share_heal: all checks passed")
