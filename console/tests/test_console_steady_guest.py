#!/usr/bin/env python3
"""A provisioned console is recognised as one, even while it still runs from
its install boot - and nothing ever writes an answer ISO back for it.

Incident 2026-11-30 ~22:51, on the production console. guest-ready-watch.py
read PROVISION.done B5, redefined the domain media-less and deleted the answer
ISO. The guest kept running: qemu was still the process started from the
INSTALL definition, so `virsh dumpxml Windows` (the live XML) still named
windows-source.iso and nivuus-unattend.iso, while `virsh dumpxml --inactive
Windows` named neither. A `nivuus update console` ran in that window. Every
activate predicate read the live XML, so the steady console looked like an
install domain: `build` wrote the answer ISO (product key, two passwords) back
to disk, `medium` built the boot overlay, and `define` tried to redefine the
install shape - refused only by domain.py's varstore guard, with "domain.py
exited with status 1" as the only line anyone saw. The rollback replayed the
same predicates, and the re-armed watch, also reading live, unlinked the ISO
the rollback had just written: "could not hand nivuus-unattend.iso to the
qemu user: No such file".

The two fixtures are that day's domain, read on the host (see their first
line). The disk identity is resolved the way production resolves it: sysfs
knows nothing (the NVMe is bound to vfio-pci), only resolve's recorded fact.

Run: python3 console/tests/test_console_steady_guest.py
"""
import contextlib
import importlib.util
import io
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
CONSOLE = HERE.parent
FIXTURES = HERE / "fixtures"
sys.path.insert(0, str(CONSOLE))
sys.path.insert(0, str(CONSOLE / "guest"))
sys.path.insert(0, str(HERE))

import guest_steps as steps  # noqa: E402
import desk_agent_fixture  # noqa: E402

desk_agent_fixture.isolate()


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


activate = _load("console_activate", CONSOLE / "hooks" / "activate.py")
watch = _load("guest_ready_watch", CONSOLE / "host" / "guest-ready-watch.py")

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


PERSISTENT = (FIXTURES / "steady-domain-inactive.xml").read_text()
LIVE = (FIXTURES / "steady-domain-live.xml").read_text()
WORKDIR_ON_HOST = "/var/lib/nivuus/guest"
check("(fixture) the live XML still names the answer ISO",
      f"{WORKDIR_ON_HOST}/nivuus-unattend.iso" in LIVE, True)
check("(fixture) the persistent definition names no install medium",
      ".iso" in PERSISTENT, False)

# The production answers (secrets replaced) and the fact resolve recorded.
ANSWERS = {
    "dedicated_nvme": "/dev/nvme1n1", "disk_mode": "rebuild",
    "target_disk_verified": True, "retro": True,
    "admin_password": "admin-password", "ltsc_key": "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
    "apollo_password": "apollo-password",
    "windows_iso": "/media/backup/ltsc.iso",
}
HW = {"dedicated_nvme_pci": {"device": "/dev/nvme1n1", "address": "0000:03:00.0"}}


class Virsh:
    """Answers `dumpxml` and `dumpxml --inactive` separately, as libvirt
    does for a running domain. A fake keyed on the subcommand alone cannot
    tell the two apart, and would pass whichever one the code reads."""

    def __init__(self, live, persistent, state="running"):
        self.live, self.persistent, self.state = live, persistent, state
        self.calls = []

    def __call__(self, *args):
        self.calls.append(list(args))
        if args[0] == "dumpxml":
            out = self.persistent if "--inactive" in args else self.live
            return subprocess.CompletedProcess(list(args), 0, out, "")
        if args[0] == "domstate":
            return subprocess.CompletedProcess(list(args), 0, self.state + "\n", "")
        return subprocess.CompletedProcess(list(args), 1, "", "unexpected")


def refusing_runner(argv, **_kwargs):
    raise AssertionError(f"a steady console ran {argv}")


def plan(workdir, virsh):
    return {s.name: s for s in steps.plan_steps(
        dict(ANSWERS, guest_workdir=workdir), HW, workdir, virsh=virsh,
        runner=refusing_runner, size_of=lambda device: 2000398934016,
        pci_address_of=lambda disk: None,          # vfio-pci: sysfs is silent
        qemu_owner=lambda: (64055, 64055), chown=refusing_runner,
        chmod=refusing_runner, grant_ancestors=refusing_runner,
        definition_on_disk=lambda: True, varstore_exists=lambda: True)}


def host_paths(xml, workdir):
    """The fixture, moved under this test's workdir."""
    return xml.replace(WORKDIR_ON_HOST, workdir)


# --- 1. the window of the incident: running from the install boot -----------
STATES = {
    "running from its install boot (live XML still names both media)":
        lambda w: Virsh(host_paths(LIVE, w), host_paths(PERSISTENT, w)),
    "shut off (live and persistent agree)":
        lambda w: Virsh(host_paths(PERSISTENT, w), host_paths(PERSISTENT, w),
                        state="shut off"),
    "running after a power cycle":
        lambda w: Virsh(host_paths(PERSISTENT, w), host_paths(PERSISTENT, w)),
}
for label, make in STATES.items():
    with tempfile.TemporaryDirectory() as tmp:
        steps.windows_media_path(tmp).write_bytes(b"windows medium")
        before = sorted(p.name for p in pathlib.Path(tmp).iterdir())
        virsh = make(tmp)
        st = plan(tmp, virsh)
        check(f"{label}: the answer ISO reads as consumed",
              st["build"].already_done(), True)
        check(f"{label}: no boot overlay to build", st["medium"].already_done(), True)
        check(f"{label}: the domain is already defined", st["define"].already_done(), True)
        # THE INVARIANT, end to end through activate's own loop: on a steady
        # console none of these steps runs, so no secrets-bearing ISO, no
        # overlay and no redefinition can come out of an activation.
        events = []
        try:
            activate.run_steps([st[name] for name in ("build", "medium", "define")],
                               emit_fn=events.append)
        except activate.ActivationFailure as exc:
            failures.append(f"{label}: activation failed: {exc}")
        check(f"{label}: every step said 'deja fait'",
              [e["msg"].endswith("deja fait, etape ignoree") for e in events],
              [True, True, True])
        check(f"{label}: the workdir gained no file",
              sorted(p.name for p in pathlib.Path(tmp).iterdir()), before)
        check(f"{label}: only the persistent definition was asked",
              [c for c in virsh.calls if c[0] == "dumpxml"
               and "--inactive" not in c], [])

# A leftover answer ISO on a steady console, with a fingerprint that no longer
# matches: still no rebuild. The console has no reader for it.
with tempfile.TemporaryDirectory() as tmp:
    steps.windows_media_path(tmp).write_bytes(b"windows medium")
    (pathlib.Path(tmp) / "nivuus-unattend.iso").write_bytes(b"stale answer iso")
    st = plan(tmp, Virsh(host_paths(LIVE, tmp), host_paths(PERSISTENT, tmp)))
    check("steady console with a stale leftover ISO: never rebuilt",
          st["build"].already_done(), True)

# The install domain itself is untouched by the fix: both media in the
# persistent definition still mean "build".
with tempfile.TemporaryDirectory() as tmp:
    steps.windows_media_path(tmp).write_bytes(b"windows medium")
    install = host_paths(LIVE, tmp)
    st = plan(tmp, Virsh(install, install))
    check("an install-shaped definition still needs its answer ISO",
          st["build"].already_done(), False)

# --- 2. why `define` exited 1 that day --------------------------------------
# The replayed define carried --replace, so guard_replace passed; the
# varstore the install created was there, so guard_fresh_varstore refused.
import domain  # noqa: E402

try:
    domain.guard_fresh_varstore(exists=True, keyed_varstore=False)
    failures.append("guard_fresh_varstore let an install define reuse a varstore")
except domain.DomainError as exc:
    refusal = str(exc)

# --- 3. that refusal now reaches the operator -------------------------------
try:
    # The refusal travels through the environment, never argv: the error
    # message quotes argv, so a refusal written there would be found in it
    # whether or not stderr was captured.
    steps.default_runner(
        [sys.executable, "-c", "import os, sys; sys.stderr.write("
         "'noise\\nerror: ' + os.environ['REFUSAL'] + '\\n'); sys.exit(1)"],
        env=dict(os.environ, REFUSAL=refusal))
    failures.append("default_runner accepted a non-zero exit")
except steps.GuestBuildError as exc:
    line = activate.classify("define", activate.StepCommandFailed(str(exc)))
    check("the classified line quotes domain.py's own refusal",
          "already exists" in line and "virsh undefine" in line, True)
    check("and stays one line", "\n" in line, False)
import guest_step  # noqa: E402

try:
    steps.default_runner([sys.executable, "-c",
                          "import sys; sys.stderr.write('x' * 5000); sys.exit(1)"])
except steps.GuestBuildError as exc:
    check("a long stderr is bounded in the refusal",
          len(str(exc)) < 200 + getattr(guest_step, "STDERR_TAIL_CHARS", 0), True)

# --- 4. the watch: a re-armed READY tick deletes nothing new -----------------
# On a domain it already redefined, the next READY tick must read the
# persistent definition: it names no answer ISO, so the file now at that path
# is someone else's (an activation's) and is never unlinked.
unlinked = []
with tempfile.TemporaryDirectory() as tmp:
    state_path = os.path.join(tmp, "state.json")
    watch.save_state(state_path, {"first_running_at": 1000.0})
    live_reads = []
    watch.query_definition = lambda: PERSISTENT
    watch.query_dumpxml = lambda *a, **k: live_reads.append(1) or LIVE
    with contextlib.redirect_stdout(io.StringIO()), \
            contextlib.redirect_stderr(io.StringIO()):
        watch.main(domstate_fn=lambda: "running", ip_fn=lambda: "192.0.2.2",
                   probe_fn=lambda ip: True,
                   marker_fn=lambda ip: "provision_version=B5\n",
                   failure_fn=lambda ip: "", version_fn=lambda: "B5",
                   redefine_fn=lambda: True, stop_fn=lambda: None,
                   state_path=state_path, now_fn=lambda: 5000.0,
                   unlink_fn=unlinked.append)
check("re-armed READY tick on a redefined domain: nothing unlinked", unlinked, [])
check("the watch's media questions never read the live XML", live_reads, [])


def _run_query(inactive):
    seen = []
    watch_domain = sys.modules["guest_ready_domain"]
    fn = getattr(watch_domain, "query_definition" if inactive else "query_dumpxml",
                 None)
    if fn is None:
        return None
    fn(run=lambda argv, **kw: seen.append(argv)
       or subprocess.CompletedProcess(argv, 0, "<domain/>", ""))
    return seen[0]


check("query_definition asks for the persistent definition",
      _run_query(True), ["virsh", "dumpxml", "--inactive", "Windows"])
check("query_dumpxml stays live (find_guest_ip needs the running MAC)",
      _run_query(False), ["virsh", "dumpxml", "Windows"])

if failures:
    for item in failures:
        print(f"FAIL - {item}")
    sys.exit(1)
print("OK - a steady console is recognised from its persistent definition, "
      "and no activation writes an answer ISO for it")
