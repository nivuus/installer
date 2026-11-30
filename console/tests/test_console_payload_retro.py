#!/usr/bin/env python3
"""The `payload` step against the retrogaming answer, and where retro comes from.

Measured on the reference host on 2026-11-30: a payload staged with
retro=false, then the answer switched to retro=true. activate reported
"payload: already done", and build.py refused a moment later with
"offline payload incomplete: 7zr.exe ... Python installer ... in
<workdir>/payload/retro". The predicate asked a different question from the
build's own completeness check, so the one step that could fetch the missing
files was skipped.

These cases pin the predicate to build.py's check (payload.missing_binaries,
with the same retro decision) and pin the retro wheel to a released, hashed
artefact of nivuus/retro instead of a checkout nothing installs on a target.

Run: python3 console/tests/test_console_payload_retro.py
"""
import json
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
CONSOLE = HERE.parent
sys.path.insert(0, str(CONSOLE))
sys.path.insert(0, str(CONSOLE / "guest"))
sys.path.insert(0, str(HERE))

import desk_agent_fixture  # noqa: E402

# No desk on this machine: the predicate reads desk's publication too.
desk_agent_fixture.isolate()

import guest_steps as steps  # noqa: E402
import fetch_payload  # noqa: E402
import payload  # noqa: E402
import pinned_installers  # noqa: E402
import retro  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


GIB = 1024 ** 3
ANSWERS = {
    "dedicated_nvme": "/dev/nvme1n1",
    "admin_password": "admin-password",
    "windows_iso": "/media/backup/ltsc.iso",
    "ltsc_key": "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
    "apollo_password": "apollo-password",
    "disk_mode": "wipe",
}


def payload_step(tmp, answers, marker):
    given = dict(ANSWERS, guest_workdir=tmp)
    given.update(answers)
    planned = steps.plan_steps(
        given, {}, tmp,
        virsh=lambda *a: subprocess.CompletedProcess(list(a), 1, "", ""),
        size_of=lambda device: 1000 * GIB,
        pci_address_of=lambda disk: "0000:03:00.0",
        qemu_owner=lambda: (0, 0), chown=lambda *a: None,
        definition_on_disk=lambda: False, retro_marker=str(marker))
    return {s.name: s for s in planned}["payload"]


def stage(payload_dir, entries):
    """Lay down one file per (subdir, glob) entry, named after its glob."""
    for subdir, pattern, _what in entries:
        target = payload_dir.joinpath(*subdir.split("/"), pattern.replace("*", "x"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"MZ")


def stage_witnesses(payload_dir, retro_on):
    for rel in steps.payload_witnesses(retro=retro_on):
        (payload_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (payload_dir / rel).write_bytes(b"MZ")


def write_marker(path, enabled):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"enabled": enabled}))


# --- 1. the field case: staged without retro, then retro switched on ----- #
with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    marker = root / "etc" / "retro.json"        # absent: the answer decides
    payload_dir = root / "payload"
    stage(payload_dir, payload.REQUIRED_BINARIES)
    stage_witnesses(payload_dir, retro_on=False)

    check("retro off: a payload carrying everything build.py requires is done",
          payload_step(tmp, {"retro": False}, marker).already_done(), True)
    check("RETRO SWITCHED ON: THE SAME PAYLOAD IS NOT DONE (2026-11-30)",
          payload_step(tmp, {"retro": True}, marker).already_done(), False)

    stage(payload_dir, payload.RETRO_BINARIES)
    check("retro on, retro globs present but not the PINNED wheel: not done",
          payload_step(tmp, {"retro": True}, marker).already_done(), False)
    stage_witnesses(payload_dir, retro_on=True)
    check("retro on, with every retro artefact and the pinned wheel: done",
          payload_step(tmp, {"retro": True}, marker).already_done(), True)

    # The predicate is build.py's own check, not a second list: a removed
    # retro artefact is exactly what build.py would name.
    (payload_dir / "retro" / "7zr.exe").unlink()
    check("retro on, 7zr.exe missing: not done",
          payload_step(tmp, {"retro": True}, marker).already_done(), False)
    check("retro off does not care about 7zr.exe",
          payload_step(tmp, {"retro": False}, marker).already_done(), True)

# --- 2. without an answer, the wizard's marker decides, as for build.py --- #
with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    marker = root / "etc" / "retro.json"
    payload_dir = root / "payload"
    stage(payload_dir, payload.REQUIRED_BINARIES)
    stage_witnesses(payload_dir, retro_on=False)
    check("no answer, no marker: retro is off, the payload is done",
          payload_step(tmp, {}, marker).already_done(), True)
    write_marker(marker, True)
    check("no answer, marker says on: retro artefacts are required",
          payload_step(tmp, {}, marker).already_done(), False)
    check("an explicit answer wins over the marker",
          payload_step(tmp, {"retro": False}, marker).already_done(), True)

# --- 3. the rest of build.py's list is required too ---------------------- #
with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    payload_dir = root / "payload"
    stage(payload_dir, payload.REQUIRED_BINARIES)
    stage_witnesses(payload_dir, retro_on=False)
    (payload_dir / "steam" / "SteamSetup.exe").unlink()
    check("a payload missing the Steam installer is not done",
          payload_step(tmp, {"retro": False}, root / "none").already_done(),
          False)

# --- 4. one decision for the marker, shared by build.py and the step ----- #
check("build.py reads the marker through console/retro.py",
      __import__("build").read_retro_marker is retro.read_retro_marker, True)
with tempfile.TemporaryDirectory() as tmp:
    marker = pathlib.Path(tmp) / "retro.json"
    check("no marker file: off", retro.read_retro_marker(str(marker)), False)
    write_marker(marker, True)
    check("enabled: true: on", retro.read_retro_marker(str(marker)), True)
    marker.write_text('{"enabled": "true"}')
    check("a string is not a boolean: off",
          retro.read_retro_marker(str(marker)), False)

# --- 5. the retro wheel is a released, hashed artefact of nivuus/retro --- #
pin = pinned_installers.RETRO_WHEEL
check("the retro wheel is pinned by digest", len(pin.sha256), 64)
check("it is a nivuus/retro release asset",
      pin.url.startswith("https://github.com/nivuus/retro/releases/download/"),
      True)
check("it is not among the installers fetched for every payload",
      pin in pinned_installers.PINNED, False)
check("its witness is required only when retro is on",
      (pathlib.Path(pin.subdir) / pin.filename in steps.payload_witnesses(retro=True),
       pathlib.Path(pin.subdir) / pin.filename in steps.payload_witnesses(retro=False)),
      (True, False))

drivers = pathlib.Path("/tmp/x")
_retro = {d.name: d for d in fetch_payload.plan_downloads(drivers, retro=True)}
_plain = {d.name for d in fetch_payload.plan_downloads(drivers)}
check("with --retro, the pinned wheel is downloaded",
      (_retro.get(pin.name) or fetch_payload.Download("", "", drivers)).sha256,
      pin.sha256)
check("it lands where payload.RETRO_BINARIES looks for it",
      _retro[pin.name].dest if pin.name in _retro else None,
      drivers / "retro" / "wheels" / pin.filename)
check("without --retro, it is not", pin.name in _plain, False)
check("a --retro-src build fetches no pinned wheel",
      pin.name in {d.name for d in fetch_payload.plan_downloads(
          drivers, retro=True, pinned_retro_wheel=False)}, False)

# build_retro_wheels() with no checkout: the pinned wheel is the source, and
# only its Windows dependencies are resolved. No `pip wheel`, no checkout.
_calls = []
_real_pip = fetch_payload._pip
with tempfile.TemporaryDirectory() as tmp:
    drivers = pathlib.Path(tmp)
    wheels = drivers / "retro" / "wheels"
    wheels.mkdir(parents=True)
    (wheels / pin.filename).write_bytes(b"PK")
    (wheels / "retro-0.0.1-py3-none-any.whl").write_bytes(b"PK")
    fetch_payload._pip = lambda args, what: _calls.append(list(args))
    try:
        fetch_payload.build_retro_wheels(None, drivers)
    finally:
        fetch_payload._pip = _real_pip
    check("no wheel is built from a checkout", [c[0] for c in _calls], ["download"])
    check("the dependencies are resolved from the pinned wheel",
          _calls[0][-1] if _calls else None, str(wheels / pin.filename))
    check("a retro wheel of another version is removed",
          sorted(p.name for p in wheels.glob("retro-*.whl")), [pin.filename])

    (wheels / pin.filename).unlink()
    try:
        fetch_payload.build_retro_wheels(None, drivers)
        failures.append("build_retro_wheels accepted a missing pinned wheel")
    except fetch_payload.FetchError as exc:
        check("a missing pinned wheel is named",
              pin.filename in str(exc), True)

if failures:
    print(f"FAIL - {len(failures)} check(s):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK - the payload step asks build.py's question, retro comes from a pinned release")
