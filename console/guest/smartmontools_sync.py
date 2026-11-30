#!/usr/bin/env python3
"""Install the pinned smartmontools in an already provisioned guest.

WHY. The console's NVMe is passed through to the guest and stays bound to
vfio-pci on the host, so only the guest can read its SMART log. The host's
MQTT agent asks for it over WinRM (`smartctl -j -a /dev/sda`, through
cmd.exe, so smartctl must be on the guest's machine Path). Provisioning
installs it since PROVISION_VERSION B5 (provision/38-smartmontools.ps1), but
a guest provisioned earlier never re-runs provisioning - the reference
console is at B1 - so this is the path that reaches it, and it also retries
a stage 38 that failed. Measured 2026-11-30: no smartctl in the guest, and
the agent's VM SMART check got nothing.

WHAT A PASS DOES (nivuus-guest-smartmontools.timer):
  1. already confirmed for this pin (version and digest in the state file):
     nothing, without contacting the guest or even libvirt.
  2. the domain must be running, else DEFERRED (logged once).
  3. the installer on the host: the payload's copy, fetched by
     fetch_payload.fetch() when absent - the same pin, the same digest check,
     the same trust-on-first-use manifest. A refusal there is an error.
  4. probe the guest: the version its smartctl reports, and whether the
     Console share is mounted. Unreachable: DEFERRED.
  5. the pinned version is there: record it, done.
  6. share not mounted: DEFERRED (nivuus-guest-share-heal brings it back).
  7. stage the installer and provision/assets/smartmontools.ps1 - the very
     script stage 38 runs - on the Console share, run it over WinRM, unstage
     the installer, record its outcome. A failure is retried at the next
     domain id (the next boot or wake of the guest), not every tick.

ONE PASS AT A TIME on the host (host_lock.py): the timer's pass and a pass
run by hand share the staging directory and the state file, and each
pass's `finally` deletes the installer it staged - the very file the other
one's guest call is about to run. A pass that finds another one running
touches nothing, the state file included, and says DEFERRED (exit 0).

Nothing here can disturb a game: the installer adds files and a Path entry,
starts no service and needs no reboot.

Exit status: 0 when installed, already there or legitimately waiting; 1 when
something needs a human.

Usage: smartmontools_sync.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import agent_sync_guest as base  # noqa: E402
import host_lock  # noqa: E402
import pinned_installers  # noqa: E402
from agent_sync_guest import GuestUnreachable, SyncError  # noqa: E402
from guest_secrets import DEFAULT_GUEST_WORKDIR  # noqa: E402

STATE_ENV = "NIVUUS_SMARTMONTOOLS_STATE"
STATE_DEFAULT = "/var/lib/nivuus/guest-smartmontools.json"
LOCK = host_lock.HostLock("smartmontools-sync", "NIVUUS_SMARTMONTOOLS_SYNC_LOCK",
                          "/run/nivuus/smartmontools-sync.lock")
# Where guest_steps.py's `payload` step lands the drivers (`<workdir>/payload`).
DRIVERS_ENV = "NIVUUS_GUEST_DRIVERS_DIR"
DRIVERS_DEFAULT = Path(DEFAULT_GUEST_WORKDIR) / "payload"

ASSET = HERE / "provision" / "assets" / "smartmontools.ps1"
STAGING_DIR = ".nivuus-tools"
PROBE_TIMEOUT_S = 120
# The asset waits at most 300 s for the installer; a ceiling, not an estimate.
INSTALL_TIMEOUT_S = 420

# smartmontools.ps1's exit codes.
GUEST_INSTALLED = 0
GUEST_ALREADY = 10

OK = 0
NEEDS_HUMAN = 1

PROBE_PS = (
    "$exe = Join-Path $env:ProgramFiles 'smartmontools\\bin\\smartctl.exe'; "
    "$v = $null; if (Test-Path -LiteralPath $exe) { "
    "$first = @(& $exe --version 2>$null) | Select-Object -First 1; "
    "if (\"$first\" -match '^smartctl (\\S+) ') { $v = $Matches[1] } else { $v = '' } }; "
    "$share = Test-Path '" + base.SHARE_LETTER + ":\\'; "
    "[Console]::Out.Write((@{version = $v; share = $share} | ConvertTo-Json -Compress))"
)


@dataclass(frozen=True)
class GuestView:
    version: str | None     # what smartctl reports; None when absent
    share: bool             # the Console share is mounted


def log(level: str, message: str) -> None:
    """One journal line; <N> is the syslog priority journald reads."""
    prefix = {"error": "<3>", "warning": "<4>", "info": "<6>"}[level]
    print(f"{prefix}smartmontools-sync: {message}", flush=True)


def state_path() -> Path:
    return Path(os.environ.get(STATE_ENV) or STATE_DEFAULT)


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise SyncError(f"{state_path()} is unreadable ({exc}); remove it to "
                        "start over (the next pass asks the guest again)") from exc
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def notice(state: dict, args, key: str, level: str, message: str) -> int:
    """Log a waiting state once, when it begins. Returns OK."""
    if args.dry_run or state.get("notice") != key:
        log(level, message)
    if not args.dry_run and state.get("notice") != key:
        state["notice"] = key
        save_state(state)
    return OK


def pinned() -> pinned_installers.PinnedInstaller:
    return pinned_installers.pin("smartmontools")


def pinned_version(pin: pinned_installers.PinnedInstaller) -> str:
    return pin.filename[len("smartmontools-"):-len(".win32-setup.exe")]


# --- the production seams ---------------------------------------------------

def local_installer(pin) -> Path:
    """The pinned installer on the host, fetched and verified when absent."""
    import fetch_payload  # noqa: PLC0415 - only when there is work to do

    drivers = Path(os.environ.get(DRIVERS_ENV) or DRIVERS_DEFAULT)
    item = fetch_payload.Download(pin.name, pin.url,
                                  drivers / pin.subdir / pin.filename, pin.sha256)
    try:
        fetch_payload.fetch(item, drivers)
    except fetch_payload.FetchError as exc:
        raise SyncError(str(exc)) from exc
    return item.dest


def parse_probe(stdout: str) -> GuestView:
    try:
        data = json.loads(stdout.strip())
        return GuestView(version=data["version"], share=bool(data["share"]))
    except (ValueError, KeyError, TypeError) as exc:
        raise SyncError(f"unreadable guest probe answer {stdout.strip()!r}: {exc}") from exc


def probe_guest() -> GuestView:
    code, out, err = base.winrm("ps", PROBE_PS, PROBE_TIMEOUT_S)
    if code != 0:
        raise SyncError(f"the guest probe failed (exit {code}): {(err or out).strip()}")
    return parse_probe(out)


def install_command(installer_name: str, pin) -> str:
    """The cmd.exe line that runs the staged asset in the guest."""
    prefix = f"{base.SHARE_LETTER}:\\{STAGING_DIR}\\"
    return (f'powershell -NoProfile -ExecutionPolicy Bypass -File "{prefix}{ASSET.name}" '
            f'-Installer "{prefix}{installer_name}" -Version {pinned_version(pin)} '
            f'-Sha256 {pin.sha256}')


def install(installer: Path, pin) -> tuple[int, str]:
    """Stage, run smartmontools.ps1, unstage the installer."""
    share = base.live_share_source()
    if not share.is_dir():
        raise SyncError(f"the Console share's host directory {share} does not exist")
    directory = share / STAGING_DIR
    directory.mkdir(mode=base.STAGING_MODE, exist_ok=True)
    os.chmod(directory, base.STAGING_MODE)
    # base._place() writes a temporary file beside each target, then renames
    # it: the guest never reads a half-copied installer. A pass killed
    # mid-copy leaves that temporary file behind; it is swept here.
    for leftover in directory.glob(".tmp-*"):
        leftover.unlink()
    staged = directory / installer.name
    base._place(installer, staged)
    base._place(ASSET, directory / ASSET.name)
    try:
        code, out, err = base.winrm("cmd", install_command(installer.name, pin),
                                    INSTALL_TIMEOUT_S)
    finally:
        staged.unlink(missing_ok=True)
    return code, (out + (("\n" + err) if err.strip() else "")).strip()


class Host:
    """The production seams, bundled so the tests can replace them."""
    domain_state = staticmethod(base.domain_state)
    domain_id = staticmethod(base.domain_id)
    local_installer = staticmethod(local_installer)
    probe_guest = staticmethod(probe_guest)
    install = staticmethod(install)


# --- the decision -----------------------------------------------------------

def sync(args, host=Host) -> int:
    """One pass, under the host-wide lock (host_lock.py). A pass that finds
    another one running touches nothing, the state file included; it is a
    waiting state (OK, the timer comes back)."""
    try:
        with LOCK.exclusive() as held:
            if held:
                return converge(args, host)
    except host_lock.LockError as exc:
        raise SyncError(str(exc)) from exc
    log("info", LOCK.deferred_message())
    return OK


def converge(args, host) -> int:
    state = load_state()
    pin = pinned()
    version = pinned_version(pin)
    want = {"version": version, "sha256": pin.sha256}
    if state.get("confirmed") == want and not args.dry_run:
        return OK

    domstate = host.domain_state()
    if domstate != "running":
        return notice(state, args, f"off:{domstate}", "info",
                      f"deferred: the guest is '{domstate}'; smartmontools {version} "
                      "is checked the next time it runs")
    # Before contacting the guest: a pin that cannot be obtained or verified
    # here is an error to fix on the host, whatever the guest holds.
    installer = host.local_installer(pin)
    dom_id = host.domain_id()
    failed = state.get("failed") or {}
    if failed.get("domain_id") == dom_id and failed.get("sha256") == pin.sha256:
        return NEEDS_HUMAN
    try:
        view = host.probe_guest()
    except GuestUnreachable as exc:
        return notice(state, args, f"unreachable:{dom_id}", "info",
                      f"deferred: the guest runs but WinRM does not answer yet ({exc})")

    if view.version == version:
        log("info", f"smartctl {version} is installed in the guest")
        if not args.dry_run:
            state.update(confirmed=want, failed=None, notice=None)
            save_state(state)
        return OK
    have = "absent" if view.version is None else f"'{view.version}'"
    if not view.share:
        return notice(state, args, f"noshare:{dom_id}", "info",
                      f"deferred: smartctl is {have} but the Console share is not "
                      f"mounted in the guest ({base.SHARE_LETTER}:); "
                      "nivuus-guest-share-heal.service restores it")
    if args.dry_run:
        log("info", f"dry run: would install smartmontools {version} (smartctl is "
                    f"{have}) from {installer}; nothing was changed")
        return OK

    log("info", f"installing smartmontools {version} in the guest (smartctl is {have})")
    try:
        code, output = host.install(installer, pin)
    except GuestUnreachable as exc:
        return notice(state, args, f"unreachable:{dom_id}", "info",
                      f"deferred: WinRM stopped answering during the install ({exc})")
    for line in output.splitlines():
        if line.strip():
            log("info", f"guest: {line.strip()}")
    result = next((line for line in reversed(output.splitlines())
                   if line.startswith("RESULT ")), f"RESULT (none) exit {code}")
    if code in (GUEST_INSTALLED, GUEST_ALREADY):
        state.update(confirmed=want, failed=None, notice=None)
        save_state(state)
        log("info", f"done: {result}")
        return OK
    state.update(failed={"domain_id": dom_id, "sha256": pin.sha256, "result": result},
                 notice=None)
    save_state(state)
    log("error", f"the install did not complete (exit {code}): {result}. It is "
                 "retried at the next boot or wake of the guest")
    return NEEDS_HUMAN


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="probe and say what would be done; change nothing")
    args = parser.parse_args(argv)
    try:
        return sync(args)
    except SyncError as exc:
        log("error", str(exc))
        return NEEDS_HUMAN


if __name__ == "__main__":
    sys.exit(main())
