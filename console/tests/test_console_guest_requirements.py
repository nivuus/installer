#!/usr/bin/env python3
"""guest/guest_requirements.py: desk's declared guest features, applied when the guest runs.

The decision logic runs against a fake host (libvirt and the guest). The
declaration is read from a temporary NIVUUS_PACKAGES_DIR. The production
seam (one WinRM call) runs for real through a fake winrm_exec.py. The
PowerShell itself needs DISM and cannot run here; its command line is
checked for what the host relies on.

Run: python3 console/tests/test_console_guest_requirements.py
"""
import argparse
import hashlib
import json
import os
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
CONSOLE = HERE.parent
sys.path.insert(0, str(CONSOLE / "guest"))
sys.path.insert(0, str(CONSOLE))

WORK = pathlib.Path(tempfile.mkdtemp(prefix="guest-requirements-"))
PACKAGES = WORK / "packages"
os.environ["NIVUUS_GUEST_REQUIREMENTS_STATE"] = str(WORK / "state.json")
os.environ["NIVUUS_PACKAGES_DIR"] = str(PACKAGES)

import agent_sync_guest  # noqa: E402
import guest_requirements as gr  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


# --- the contract with nivuus/desk ----------------------------------------------------------
FIXTURE = HERE / "fixtures" / "guest-requirements-contract.json"
# Identical in nivuus/desk's tests/test_desk_guest_requirements.py.
# Editing the fixture means editing this pin in BOTH repositories.
FIXTURE_SHA256 = "e012cbe9b404fc060295e2b115467b2a13b78b76575b263e1c68cc507bbe4721"
raw = FIXTURE.read_bytes()
check("the contract fixture is the one both repositories pinned",
      hashlib.sha256(raw).hexdigest(), FIXTURE_SHA256)
contract = json.loads(raw)
check("the declaration's file name", gr.DECLARATION_NAME, contract["file"])
check("the declaration's schema", gr.DECLARATION_SCHEMA, contract["schema"])
check("the declaration's keys", sorted(gr.DECLARATION_KEYS), sorted(contract["keys"]))
check("the feature-name pattern", gr._FEATURE_RE.pattern, contract["feature_pattern"])
check("the contract's example parses to its features",
      list(gr.parse_declaration(contract["example_text"].encode(), "example")),
      contract["example_features"])


def refused(text):
    try:
        gr.parse_declaration(text.encode(), "t")
    except agent_sync_guest.SyncError as exc:
        return str(exc)
    return None


for label, text in [
        ("not JSON", "{"),
        ("an extra key", '{"schema": 1, "windows_optional_features": ["A"], "x": 1}'),
        ("a later schema", '{"schema": 2, "windows_optional_features": ["A"]}'),
        ("a boolean schema", '{"schema": true, "windows_optional_features": ["A"]}'),
        ("an empty list", '{"schema": 1, "windows_optional_features": []}'),
        ("a duplicate", '{"schema": 1, "windows_optional_features": ["A", "A"]}'),
        ("a name that would break the guest command",
         '{"schema": 1, "windows_optional_features": ["A\'; Restart-Computer; \'"]}')]:
    check(f"declaration refused: {label}", refused(text) is not None, True)
check("a later schema names the remedy", "Update the console package" in (
    refused('{"schema": 2, "windows_optional_features": ["A"]}') or ""), True)


def declare(features=("Client-ProjFS",)):
    (PACKAGES / "desk").mkdir(parents=True, exist_ok=True)
    (PACKAGES / "desk" / gr.DECLARATION_NAME).write_text(
        json.dumps({"schema": 1, "windows_optional_features": list(features)}))


def undeclare():
    (PACKAGES / "desk" / gr.DECLARATION_NAME).unlink(missing_ok=True)


# --- the decision, against a fake host --------------------------------------------------------
def fv(name="Client-ProjFS", state="Enabled", enabled_now=False, restart=False, error=None):
    return gr.FeatureView(name=name, state=state, enabled_now=enabled_now,
                          restart=restart, error=error)


class FakeHost:
    def __init__(self, state="running", dom_id="7", views=None, unreachable=False):
        self.state, self.dom_id, self.unreachable = state, dom_id, unreachable
        self.views = [fv()] if views is None else views
        self.calls = []

    def domain_state(self):
        return self.state

    def domain_id(self):
        return self.dom_id

    def apply(self, features, dry_run):
        self.calls.append(("apply", tuple(features), dry_run))
        if self.unreachable:
            raise gr.GuestUnreachable("connection refused")
        return self.views


def reset():
    pathlib.Path(os.environ["NIVUUS_GUEST_REQUIREMENTS_STATE"]).unlink(missing_ok=True)


def run(host, dry_run=False):
    return gr.converge(argparse.Namespace(dry_run=dry_run), host=host)


# No declaration (no desk, or a desk that still did it itself): the guest is never asked.
reset()
undeclare()
host = FakeHost()
check("no declaration: exit 0, guest never contacted", (run(host), host.calls), (0, []))

declare()

# The case this whole module exists for: `nivuus update desk` with the guest hibernated.
for domstate in ("shut off", "paused"):
    reset()
    host = FakeHost(state=domstate)
    check(f"guest '{domstate}': exit 0, deferred, nothing attempted",
          (run(host), host.calls), (0, []))

# Running, WinRM not answering yet (resuming): deferred, not an error.
reset()
host = FakeHost(unreachable=True)
check("unreachable: exit 0", run(host), 0)
check("unreachable: not settled, so the next tick asks again",
      (run(host), len(host.calls)), (0, 2))

# Provisioning still running: nothing is enabled, and it is not settled.
reset()
host = FakeHost(views=None)
host.views = None
check("unprovisioned: exit 0", run(host), 0)
check("unprovisioned: asked again next tick", (run(host), len(host.calls)), (0, 2))

# ProjFS disabled -> enabled now, no restart needed: settled for this boot.
reset()
host = FakeHost(views=[fv(enabled_now=True)])
check("enabled now: exit 0", run(host), 0)
check("enabled now: the guest was asked to converge, not dry-run",
      host.calls, [("apply", ("Client-ProjFS",), False)])
check("same boot, same declaration: no second guest contact",
      (run(host), len(host.calls)), (0, 1))
host.dom_id = "8"   # a wake from hibernation is a new domain id
check("a new boot of the guest is looked at again", (run(host), len(host.calls)), (0, 2))

# A new desk version declaring more: looked at again on the same boot.
declare(("Client-ProjFS", "Microsoft-Windows-Subsystem-Linux"))
host.views = [fv(), fv(name="Microsoft-Windows-Subsystem-Linux", enabled_now=True)]
check("a changed declaration is applied on the same boot",
      (run(host), host.calls[-1][1]),
      (0, ("Client-ProjFS", "Microsoft-Windows-Subsystem-Linux")))
declare()

# Enabled, but a guest restart is needed: a warning, never a restart, and not a failure.
reset()
host = FakeHost(views=[fv(state="EnablePending", enabled_now=True, restart=True)])
check("restart pending: exit 0 (the operator's call)", run(host), 0)
state = json.loads(pathlib.Path(os.environ["NIVUUS_GUEST_REQUIREMENTS_STATE"]).read_text())
check("restart pending: logged once under its own key",
      state.get("notice"), "pending:Client-ProjFS (EnablePending)")

# A feature the guest cannot enable: needs a human, and is retried at the next tick.
reset()
host = FakeHost(views=[fv(state=None, error="Feature name Client-ProjFS is unknown.")])
check("guest error: exit 1", run(host), 1)
check("guest error: not settled, retried next tick", (run(host), len(host.calls)), (1, 2))

# A feature missing from the guest's answer is an error, never silently "fine".
reset()
host = FakeHost(views=[])
check("missing from the answer: exit 1", run(host), 1)

# --dry-run reads only, and records nothing.
reset()
host = FakeHost(views=[fv(state="Disabled")])
check("dry run: exit 0", run(host, dry_run=True), 0)
check("dry run: the guest is asked read-only", host.calls[-1][2], True)
check("dry run: nothing recorded",
      pathlib.Path(os.environ["NIVUUS_GUEST_REQUIREMENTS_STATE"]).exists(), False)

# An unreadable declaration is a named refusal through main(), never a traceback.
reset()
(PACKAGES / "desk" / gr.DECLARATION_NAME).write_text("{")
check("bad declaration: main() exits 1", gr.main([]), 1)
declare()

# --- the guest command ---------------------------------------------------------------------
cmd = gr.command(("Client-ProjFS",), dry_run=False)
check("command: gated on the provisioning marker", gr.PROVISION_MARKER in cmd, True)
check("command: never restarts the guest",
      ("-NoRestart" in cmd, "Restart-Computer" in cmd), (True, False))
check("command: the feature is quoted as a literal", "@('Client-ProjFS')" in cmd, True)
check("command: dry run never enables",
      "if ($false -and" in gr.command(("Client-ProjFS",), dry_run=True), True)
check("command: converging run may enable", "if ($true -and" in cmd, True)

check("answer: one feature (PS 5.1 unwraps a one-element array)",
      gr.parse_answer('{"provisioned":true,"features":{"name":"Client-ProjFS",'
                      '"state":"Enabled","enabled_now":false,"restart":false,"error":null}}'),
      [fv()])
check("answer: not provisioned", gr.parse_answer('{"provisioned":false}'), None)
try:
    gr.parse_answer("garbage")
    check("answer: garbage refused", False, True)
except agent_sync_guest.SyncError:
    pass

# --- the production seam, through a fake winrm_exec.py --------------------------------------
fakes = WORK / "fakes"
fakes.mkdir()
fake_winrm = fakes / "winrm_exec.py"
fake_winrm.write_text(
    "import json, os, sys\n"
    "open(os.environ['FAKE_LOG'], 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
    "sys.stdout.write(os.environ.get('FAKE_OUT', ''))\n"
    "sys.stderr.write(os.environ.get('FAKE_ERR', ''))\n"
    "sys.exit(int(os.environ.get('FAKE_EXIT', '0')))\n")
os.environ["FAKE_LOG"] = str(fakes / "log")
agent_sync_guest.WINRM_EXEC = fake_winrm
os.environ.update(FAKE_EXIT="0", FAKE_OUT='{"provisioned":false}')
check("seam: a ps call that answers", gr.apply(("Client-ProjFS",), False), None)
check("seam: sent in ps mode", json.loads((fakes / "log").read_text().splitlines()[-1])[0], "ps")
os.environ.update(FAKE_EXIT="69", FAKE_ERR="error: cannot reach guest")
try:
    gr.apply(("Client-ProjFS",), False)
    check("seam: unreachable raises GuestUnreachable", False, True)
except gr.GuestUnreachable:
    pass
os.environ.update(FAKE_EXIT="1", FAKE_ERR="boom")
try:
    gr.apply(("Client-ProjFS",), False)
    check("seam: a failing command raises SyncError", False, True)
except agent_sync_guest.SyncError:
    pass

if failures:
    print(f"FAIL ({len(failures)})")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK - guest requirements tests passed")
