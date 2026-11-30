#!/usr/bin/env python3
"""guest-ready-watch.py on a guest that finished provisioning long ago.

Measured on the production console on 2026-11-30: the readiness timer was
active (every `nivuus update console` re-arms it) and its state file said
"classification": "failed", naming a three-month-old NVIDIA failure. Two
causes, each pinned here:

  1. PROVISION.failed outlives the failure it describes. On that guest it
     was newer than provision.started, so it counted as current, although
     the stage it names (10-nvidia.ps1.done) and the whole sequence
     (PROVISION.done) completed after it.
  2. The guest's marker carries B1 while the package ships B4, and its
     domain carries no install media. No installation is in progress, so
     waiting could only end in FAILED after the timeout - forever re-armed.

The values below are the guest's own files, read that day.

Run: python3 console/tests/test_console_guest_ready_outdated.py
"""
import contextlib
import importlib.util
import io
import os
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "console" / "host" / "guest-ready-watch.py"
sys.path.insert(0, str(ROOT / "console" / "guest"))

spec = importlib.util.spec_from_file_location("guest_ready_watch", SCRIPT)
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


PRODUCTION_MARKER = ("provision_version=B1\n"
                     "completed=2026-08-26T18:39:36.5576588+02:00\n"
                     "computer=NIVUUS-WIN\nagent_session=2\n")
PRODUCTION_STATE = (
    "==provision.started==\n2026-08-26T18:36:45.5978447+02:00\n"
    "==PROVISION.failed==\nstage=10-nvidia.ps1\n"
    "failed=2026-08-26T18:37:10.9575117+02:00\n"
    "error=NVIDIA installer exited -469762040\n"
    "==00-bootstrap.ps1.done==\n2026-08-26T18:35:44.1+02:00\n"
    "==10-nvidia.ps1.done==\n2026-08-26T18:38:48.0517330+02:00\n"
    "==99-marker.ps1.done==\n2026-08-26T18:39:36.6655387+02:00\n"
    "==PROVISION.done==\n" + PRODUCTION_MARKER)

# --- 1. a failure superseded by what came after it --------------------------
check("production: the August NVIDIA failure is not the current state",
      watch.provisioning_failure(PRODUCTION_STATE), None)

FAILED_ONLY = ("==provision.started==\n2026-11-14T10:00:00+01:00\n"
               "==PROVISION.failed==\nstage=30-steam.ps1\n"
               "failed=2026-11-14T10:20:00+01:00\nerror=Steam exited 1\n"
               "==25-apollo.ps1.done==\n2026-11-14T10:10:00+01:00\n")
check("a failure no later stamp supersedes is current",
      (watch.provisioning_failure(FAILED_ONLY) or {}).get("stage"), "30-steam.ps1")
check("a stamp of ANOTHER stage does not supersede it",
      watch.provisioning_failure(
          FAILED_ONLY + "==31-explorer.ps1.done==\n2026-11-14T10:30:00+01:00\n"
      ) is not None, True)
check("a stamp of the failed stage written after it supersedes it",
      watch.provisioning_failure(
          FAILED_ONLY + "==30-steam.ps1.done==\n2026-11-14T10:25:00+01:00\n"), None)
check("a stamp of the failed stage written BEFORE it does not",
      watch.provisioning_failure(
          FAILED_ONLY + "==30-steam.ps1.done==\n2026-11-14T09:00:00+01:00\n"
      ) is not None, True)
check("a PROVISION.done completed after it supersedes it",
      watch.provisioning_failure(
          FAILED_ONLY + "==PROVISION.done==\nprovision_version=B4\n"
          "completed=2026-11-14T11:00:00+01:00\n"), None)
check("an unreadable stamp time is no evidence: the failure counts",
      watch.provisioning_failure(
          FAILED_ONLY + "==30-steam.ps1.done==\nnot a date\n") is not None, True)

import provision_state  # noqa: E402
check("the state script lists the stamps rather than naming the guest's stage",
      ("Get-ChildItem" in provision_state.STATE_SCRIPT
       and "*.done" in provision_state.STATE_SCRIPT), True)

# --- 2. a finished, older guest on a media-less domain ----------------------
STEADY_XML = ("<domain><devices><disk type='file' device='disk'>"
              "<source file='/var/lib/x.qcow2'/></disk></devices></domain>")
INSTALL_XML = ("<domain><devices>"
               "<disk type='file' device='cdrom'><source file='/w/windows-source.iso'/></disk>"
               f"<disk type='file' device='cdrom'><source file='/w/{watch.ANSWER_ISO_NAME}'/></disk>"
               "</devices></domain>")


def tick(xml, elapsed_s, marker=PRODUCTION_MARKER, state_text=PRODUCTION_STATE,
         seed=None):
    stopped, redefined = [], []
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "state.json")
        watch.save_state(path, dict({"first_running_at": 1000.0}, **(seed or {})))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            watch.main(domstate_fn=lambda: "running", ip_fn=lambda: "192.0.2.2",
                       probe_fn=lambda ip: True, marker_fn=lambda ip: marker,
                       failure_fn=lambda ip: state_text, version_fn=lambda: "B4",
                       redefine_fn=lambda: redefined.append(1) or True,
                       stop_fn=lambda: stopped.append(1), state_path=path,
                       now_fn=lambda: 1000.0 + elapsed_s, dumpxml_fn=lambda: xml,
                       unlink_fn=lambda p: None)
        return (watch.load_state(path).get("classification"), bool(stopped),
                bool(redefined), out.getvalue())


state, stopped, redefined, out = tick(STEADY_XML, 30)
check("production replay, first tick: outdated, not installing", state, "outdated")
check("outdated is terminal: the timer stops", stopped, True)
check("outdated never redefines the production domain", redefined, False)
check("the journal names both versions and the debt",
      all(word in out for word in ("B1", "B4", "C7")), True)
check("and does not report the August failure", "NVIDIA" in out, False)

state, stopped, redefined, _ = tick(STEADY_XML, 3 * 3600)
check("production replay past the timeout: still outdated, never failed",
      (state, stopped, redefined), ("outdated", True, False))

state, stopped, redefined, _ = tick(INSTALL_XML, 60)
check("an older marker WITH install media is a rebuild in progress",
      (state, stopped, redefined), ("installing", False, False))

state, stopped, _, _ = tick("", 60)
check("libvirt not answering proves nothing: not outdated",
      (state, stopped), ("installing", False))

state, stopped, _, _ = tick("<domain", 60)
check("an unparseable definition proves nothing: not outdated",
      (state, stopped), ("installing", False))

state, stopped, _, _ = tick(STEADY_XML, 60,
                            seed={"answer_iso_pending": ["/w/nivuus-unattend.iso"]})
check("an answer ISO still to delete keeps the watch going",
      (state, stopped), ("installing", False))

state, stopped, _, _ = tick(STEADY_XML, 60, marker="")
check("no marker at all is not an outdated guest", (state, stopped),
      ("installing", False))

state, stopped, _, _ = tick(STEADY_XML, 60, state_text=FAILED_ONLY)
check("a current failure still wins over outdated", state, "failed")

state, stopped, redefined, _ = tick(STEADY_XML, 60,
                                    marker="provision_version=B4\n")
check("the current version on a media-less domain is still READY",
      (state, stopped, redefined), ("ready", True, True))

if failures:
    for item in failures:
        print(f"FAIL - {item}")
    sys.exit(1)
print("OK - a superseded PROVISION.failed is not the guest's state, and a "
      "finished guest of an older payload on a media-less domain is "
      "reported OUTDATED once, without redefinition, and stops the timer")
