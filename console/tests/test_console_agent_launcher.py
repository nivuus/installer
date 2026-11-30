#!/usr/bin/env python3
"""guest/agent_sync.py: the launcher, its data, and retention.

run-agent.ps1 is code from this repository; agent-env.psd1 is its data,
rendered from desk's environment file (console/agent_identity.py). Both are
delivered with desk's binary as one bundle (guest/agent_bundle.py), and the
same pass owns retention in C:\\nivuus\\agent. Same harness as
test_console_agent_sync.py; the guest-side transaction is tested in
test_update_agent.ps1.

Run: python3 console/tests/test_console_agent_launcher.py
"""
import hashlib
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from agent_sync_fixture import (  # noqa: E402
    CONSOLE, WORK, FakeHost, agent_bundle, agent_sync, args, desk_agent,
    desk_installed, guest, publish, reset_state, state, view)

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


desk_installed()
NEWER = publish(b"newer agent", "1.2.12")
saved_log = agent_sync.log
update_ps1 = (CONSOLE / "guest" / "update-agent.ps1").read_text(encoding="utf-8")

# --- the launcher and its data: one source, delivered like the binary -----------------
# desk.env as desk's hooks write it (PLATEFORME_PORT at install, AGENT_VM and
# AGENT_SECRET appended by activate once enrolled).
import agent_identity  # noqa: E402

SECRET = "s3cr3t-Enrolment-Value"
desk_env = WORK / "desk.env"


def write_desk_env(**extra):
    lines = ["PLATEFORME_HOTE=192.168.3.1", "PLATEFORME_PORT=3445"]
    lines += [f"{k}={v}" for k, v in extra.items()]
    desk_env.write_text("\n".join(lines) + "\n")


def must_refuse(label, **extra):
    write_desk_env(**extra)
    try:
        agent_identity.read_identity()
        failures.append(f"{label}: accepted")
    except agent_identity.IdentityError as exc:
        check(f"{label}: the refusal never quotes the secret", SECRET in str(exc), False)


desk_env.unlink(missing_ok=True)
check("identity: no desk.env is no desk", agent_identity.read_identity(), None)
write_desk_env()
ident = agent_identity.read_identity()
check("identity: desk installed, not enrolled", (ident.port, ident.enrolled), (3445, False))
must_refuse("identity: half an enrolment", AGENT_VM="vm-1")
must_refuse("identity: a quote in the secret", AGENT_VM="vm-1", AGENT_SECRET=SECRET + "'x")
desk_env.write_text("AGENT_VM=vm-1\nAGENT_SECRET=x\n")
try:
    agent_identity.read_identity()
    failures.append("identity: no port accepted")
except agent_identity.IdentityError:
    pass
write_desk_env(AGENT_VM="677a3953-14c7-4364-92c3-bd17ecddf8d2", AGENT_SECRET=SECRET)
ident = agent_identity.read_identity()
check("identity: rendered as the launcher reads it", ident.render().splitlines()[2:],
      ["@{", "    SignalingUrl = 'ws://192.168.3.1:3445'",
       "    AgentVm = '677a3953-14c7-4364-92c3-bd17ecddf8d2'",
       f"    AgentSecret = '{SECRET}'", "}"])
launcher_text = agent_bundle.LAUNCHER.read_text(encoding="utf-8")
for key in ("SignalingUrl", "AgentVm", "AgentSecret"):
    check(f"run-agent.ps1 reads {key}", f"$identity.{key}" in launcher_text, True)
check("run-agent.ps1 reads agent-env.psd1 beside it",
      "Join-Path $PSScriptRoot 'agent-env.psd1'" in launcher_text, True)
check("run-agent.ps1 keeps the product mode", "$env:SUPERVISEUR   = '1'" in launcher_text, True)
check("run-agent.ps1 carries no endpoint or secret of its own",
      re.search(r"^\s*\$env:(SIGNALING_URL|AGENT_VM|AGENT_SECRET)\s*=\s*'",
                launcher_text, re.M) is None, True)

published = desk_agent.published_agent()
bundle = agent_bundle.wanted(published)
LAUNCHER_SHA = hashlib.sha256(agent_bundle.LAUNCHER.read_bytes()).hexdigest()
check("bundle: enrolled, the launcher is managed",
      (bundle.manages_launcher, bundle.launcher_sha256), (True, LAUNCHER_SHA))
HAND = hashlib.sha256(b"hand-edited launcher").hexdigest()
in_sync = dict(sha=NEWER, launcher=LAUNCHER_SHA, identity=bundle.identity_sha256)

# The production guest on 2026-11-30: binary adopted, launcher edited by hand.
reset_state({"adopted": True, "guest": {"sha256": NEWER, "domain_id": "3"}})
host = FakeHost(view=view(sha=NEWER, launcher=HAND, strays=("agent.exe.sauvegarde-lot17",)))
check("hand-edited launcher: exit", agent_sync.sync(args(), host), 0)
check("hand-edited launcher: awaits adoption, nothing staged", "stage" in host.calls, False)
lines = []
agent_sync.log = lambda level, message: lines.append(message)
host = FakeHost(view=view(sha=NEWER, launcher=HAND, strays=("agent.exe.sauvegarde-lot17",)))
agent_sync.sync(args(dry_run=True, adopt=True), host)
agent_sync.log = saved_log
check("dry run: names the parts it would replace",
      any("run-agent.ps1, agent-env.psd1" in line for line in lines), True)
check("dry run: names what retention would remove",
      any("agent.exe.sauvegarde-lot17" in line for line in lines), True)
check("dry run: nothing staged", "stage" in host.calls, False)
host = FakeHost(view=view(sha=NEWER, launcher=HAND))
check("adopt the directory: exit", agent_sync.sync(args(adopt=True), host), 0)
check("adopt the directory: the launcher and its data only",
      (host.calls[-3:], host.parts), (["stage", "update", "unstage"],
                                      ["run-agent.ps1", "agent-env.psd1"]))
check("adopt the directory: for good", state().get("adopted_directory"), True)
check("adopt the directory: the bundle is recorded", state()["guest"]["bundle"], bundle.key)
host = FakeHost(view=view(**in_sync))
check("cached bundle: exit", agent_sync.sync(args(), host), 0)
check("cached bundle: only libvirt asked", host.calls, ["domstate"])

# desk re-enrols: a new secret is a new bundle, delivered without a flag.
write_desk_env(AGENT_VM="677a3953-14c7-4364-92c3-bd17ecddf8d2", AGENT_SECRET=SECRET + "2")
host = FakeHost(view=view(**in_sync))
check("new enrolment: exit", agent_sync.sync(args(), host), 0)
check("new enrolment: only agent-env.psd1 is delivered", host.parts, ["agent-env.psd1"])

# Not enrolled (yet, or any more): the launcher is left alone.
write_desk_env()
reset_state({"adopted": True, "adopted_directory": True})
host = FakeHost(view=view(sha=NEWER, launcher=HAND))
check("not enrolled: exit", agent_sync.sync(args(), host), 0)
check("not enrolled: a port-only identity is never delivered", "stage" in host.calls, False)
write_desk_env(AGENT_VM="vm-1")
try:
    agent_sync.sync(args(), FakeHost(view=view(sha=NEWER)))
    failures.append("half an enrolment: delivered")
except guest.SyncError:
    pass

# Retention on a guest in sync.
write_desk_env(AGENT_VM="677a3953-14c7-4364-92c3-bd17ecddf8d2", AGENT_SECRET=SECRET)
in_sync = dict(sha=NEWER, launcher=LAUNCHER_SHA,
               identity=agent_bundle.wanted(published).identity_sha256)
reset_state({"adopted": True})
host = FakeHost(view=view(strays=("run-agent.ps1.bak-vars-only",), **in_sync))
agent_sync.sync(args(), host)
check("strays on a guest whose directory is not adopted: kept", "prune" in host.calls, False)
reset_state({"adopted": True, "adopted_directory": True})
host = FakeHost(view=view(strays=("run-agent.ps1.bak-vars-only",), **in_sync),
                update=(0, "RESULT pruned ok"))
check("retention: exit", agent_sync.sync(args(), host), 0)
check("retention: pruned without staging a binary", host.calls[-3:],
      ["stage-script", "prune", "unstage"])
host = FakeHost(view=view(strays=("x.exe.old",), **in_sync), update=(30, "RESULT refused"))
reset_state({"adopted": True, "adopted_directory": True})
check("retention failing: needs a human", agent_sync.sync(args(), host), 1)
check("retention failing: the bundle is not held", "held" in state(), False)

# The staging half, for real: the secret lands 0600, never on a command line.
share2 = WORK / "share2"
share2.mkdir()
bundle = agent_bundle.wanted(published)
staged = guest.stage(published, share2, bundle=bundle,
                     parts=["run-agent.ps1", "agent-env.psd1"])
secret_file = share2 / ".nivuus-agent" / "agent-env.psd1"
check("stage: agent-env.psd1 is rendered", secret_file.read_text(), bundle.identity.render())
check("stage: agent-env.psd1 is 0600", secret_file.stat().st_mode & 0o777, 0o600)
check("stage: the launcher is the asset",
      (share2 / ".nivuus-agent" / "run-agent.ps1").read_bytes(), agent_bundle.LAUNCHER.read_bytes())
command = guest.update_command(staged, published)
check("command: names both parts with their digests",
      (f'-LauncherSource "G:\\.nivuus-agent\\run-agent.ps1" -LauncherSha256 {LAUNCHER_SHA}' in command,
       f'-IdentitySource "G:\\.nivuus-agent\\agent-env.psd1" -IdentitySha256 {bundle.identity_sha256}'
       in command), (True, True))
check("command: never the secret", SECRET in command, False)
check("command: prune", guest.update_command(staged, published, prune=True).endswith("-Prune"), True)
guest.unstage(staged)
check("unstage: the secret is gone from the share", secret_file.exists(), False)

# Retention's pattern: one in each language, the same.
check("the stray pattern is update-agent.ps1's",
      f"$StrayPattern = '{agent_bundle.STRAY_PATTERN}'" in update_ps1, True)
names = ["agent.exe", "agent.exe.previous", "agent.exe.rejected", "agent.exe.new",
         "agent.exe.sauvegarde-lot17", "run-agent.ps1", "run-agent.ps1.bak-vars-only",
         "agent-env.psd1.previous", "agent-env.psd1.x", "agent.log", "notes.txt",
         "agent.exe.previous.bak"]
check("the stray pattern keeps the parts, .previous and .rejected only",
      [n for n in names if re.match(agent_bundle.STRAY_PATTERN, n)],
      ["agent.exe.new", "agent.exe.sauvegarde-lot17", "run-agent.ps1.bak-vars-only",
       "agent-env.psd1.x", "agent.exe.previous.bak"])
check("probe: hashes agent-env.psd1, never reads it", "Get-Content" in guest.PROBE_PS, False)
check("probe parse: one stray serialised as a string",
      guest.parse_probe('{"sha256":"ab","running":true,"streaming":null,"share":true,'
                        '"launcher":"c","identity":null,"strays":"agent.exe.old"}').strays,
      ("agent.exe.old",))
agent40 = (CONSOLE / "guest" / "provision" / "40-agent.ps1").read_text(encoding="utf-8")
check("40-agent.ps1 lays agent-env.psd1 next to the launcher",
      "config\\agent-env.psd1" in agent40 and "'agent-env.psd1'" in agent40, True)

# The build renders the same identity for a fresh guest.
import build  # noqa: E402
import payload  # noqa: E402
write_desk_env(AGENT_VM="vm-1", AGENT_SECRET=SECRET)
check("build: renders agent-env.psd1 from desk.env",
      build.build_agent_identity().render(), agent_identity.read_identity().render())
desk_env.unlink()
try:
    build.build_agent_identity()
    failures.append("build: an agent without desk.env was rendered")
except payload.PayloadError as exc:
    check("build: the refusal names desk.env", str(desk_env) in str(exc), True)

if failures:
    for line in failures:
        print("FAIL", line)
    sys.exit(1)
print("test_console_agent_launcher: all checks passed")
