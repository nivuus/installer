#!/usr/bin/env python3
"""Apply what desk declares it needs inside the Windows guest, when it runs.

desk's agent needs Windows optional features the guest does not ship
enabled: its file bridge runs on ProjFS (`Client-ProjFS`). desk used to
enable it from its own activate hook, over this package's WinRM path, and
failed the whole `nivuus update desk` whenever the guest was off or
hibernated - most of its life (vm-idle-shutdown.sh). The guest, its power
cycle and its WinRM access are this package's, exactly as for desk's agent
binary (agent_sync.py): desk DECLARES, console APPLIES at the point of use.

THE DECLARATION. desk ships `guest-requirements.json` at its package root;
the engine copies the package tree to `<NIVUUS_PACKAGES_DIR>/desk/`, so the
file always matches the installed desk version:

    {"schema": 1, "windows_optional_features": ["Client-ProjFS"]}

The path and format are a contract with nivuus/desk:
`tests/fixtures/guest-requirements-contract.json` is the same file in both
repositories, pinned by its sha256 on both sides. No file (no desk, or a
desk older than the declaration, which still did it itself): nothing to do.
A file this module does not understand: refused, named, never guessed.

WHEN (nivuus-guest-requirements.timer): every few minutes. A pass that finds
the guest off says so once and does nothing; the guest is contacted once per
boot of it (libvirt domain id - a new one at every start and every wake from
hibernation), so a running guest costs two virsh queries per tick.

WHAT A PASS DOES:
  1. read desk's declaration (none: nothing to do).
  2. the domain must be running, else deferred.
  3. already settled for this boot of the guest and this declaration: done,
     without contacting the guest.
  4. one WinRM call: on a provisioned guest (PROVISION.done present - never
     DISM while provisioning runs), read each feature's state and enable
     those neither Enabled nor EnablePending, with -NoRestart. WinRM not
     answering yet: deferred.
  5. Enabled everywhere: settled, logged once. A feature that needs a
     restart of the guest to take effect (EnablePending, or RestartNeeded
     from the enable just made) is logged as a warning once, and the guest
     is NEVER restarted: that is the operator's call, and a wake from
     hibernation is not a restart. It is looked at again at the next boot.
  6. a feature that cannot be read or enabled: an error, and the unit
     fails; the next tick tries again.

Exit status: 0 when the guest satisfies the declaration, is waiting for a
restart, or is not there to ask; 1 when something needs a human.

Usage: guest_requirements.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import agent_sync_guest as base  # noqa: E402
import desk_agent  # noqa: E402
from agent_sync_guest import GuestUnreachable, SyncError  # noqa: E402

STATE_ENV = "NIVUUS_GUEST_REQUIREMENTS_STATE"
STATE_DEFAULT = "/var/lib/nivuus/guest-requirements.json"

# The contract with nivuus/desk. Change nothing here without changing the
# shared fixture and desk's guest-requirements.json together.
DECLARATION_NAME = "guest-requirements.json"
DECLARATION_SCHEMA = 1
DECLARATION_KEYS = frozenset({"schema", "windows_optional_features"})
_FEATURE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")

# 99-marker.ps1 writes it as provisioning's very last act.
PROVISION_MARKER = r"C:\nivuus\state\PROVISION.done"
# Enabling a feature is a DISM servicing operation: minutes on a slow guest.
APPLY_TIMEOUT_S = 900

OK = 0
NEEDS_HUMAN = 1


def log(level: str, message: str) -> None:
    """One journal line; <N> is the syslog priority journald reads."""
    prefix = {"error": "<3>", "warning": "<4>", "info": "<6>"}[level]
    print(f"{prefix}guest-requirements: {message}", flush=True)


# --- desk's declaration ------------------------------------------------------

def declaration_path() -> Path:
    packages = os.environ.get(desk_agent.PACKAGES_DIR_ENV) or desk_agent.PACKAGES_DIR_DEFAULT
    return Path(packages) / "desk" / DECLARATION_NAME


def parse_declaration(raw: bytes, origin: str) -> tuple[str, ...]:
    """The declared feature names, or SyncError naming what is wrong."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SyncError(f"{origin} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) != DECLARATION_KEYS:
        keys = sorted(data) if isinstance(data, dict) else type(data).__name__
        raise SyncError(f"{origin} carries {keys}, expected exactly "
                        f"{sorted(DECLARATION_KEYS)}")
    if data["schema"] != DECLARATION_SCHEMA or isinstance(data["schema"], bool):
        raise SyncError(f"{origin} is at schema {data['schema']!r}; this console "
                        f"reads schema {DECLARATION_SCHEMA}. Update the console package.")
    features = data["windows_optional_features"]
    if not isinstance(features, list) or not features:
        raise SyncError(f"{origin}: windows_optional_features must be a non-empty list")
    bad = [f for f in features if not (isinstance(f, str) and _FEATURE_RE.fullmatch(f))]
    if bad:
        # Validated here because each name ends up on a guest command line.
        raise SyncError(f"{origin}: not a Windows feature name: {bad!r}")
    if len(set(features)) != len(features):
        raise SyncError(f"{origin}: a feature is declared twice")
    return tuple(features)


def read_declaration() -> tuple[str, ...] | None:
    path = declaration_path()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SyncError(f"{path} is unreadable: {exc}") from exc
    return parse_declaration(raw, str(path))


# --- The guest ---------------------------------------------------------------

@dataclass(frozen=True)
class FeatureView:
    name: str
    state: str | None       # DISM's state after this pass; None on error
    enabled_now: bool       # this pass ran Enable-WindowsOptionalFeature
    restart: bool           # a restart of the guest is needed to take effect
    error: str | None


def command(features, dry_run: bool) -> str:
    """The PowerShell run in the guest. Read-only when dry_run."""
    names = ",".join(f"'{f}'" for f in features)   # validated by parse_declaration
    enable = "$false" if dry_run else "$true"
    return (
        "$ErrorActionPreference = 'Stop'; "
        f"if (-not (Test-Path '{PROVISION_MARKER}')) "
        "{ [Console]::Out.Write('{\"provisioned\":false}'); exit 0 }; "
        "$out = @(); "
        f"foreach ($n in @({names})) {{ "
        "$v = @{name = $n; state = $null; enabled_now = $false; restart = $false; error = $null}; "
        "try { $s = [string](Get-WindowsOptionalFeature -Online -FeatureName $n).State; "
        "if (-not $s) { throw \"no such optional feature\" }; "
        f"if ({enable} -and $s -ne 'Enabled' -and $s -ne 'EnablePending') {{ "
        "$r = Enable-WindowsOptionalFeature -Online -FeatureName $n -NoRestart; "
        "$v.enabled_now = $true; $v.restart = [bool]$r.RestartNeeded; "
        "$s = [string](Get-WindowsOptionalFeature -Online -FeatureName $n).State }; "
        "$v.state = $s; if ($s -eq 'EnablePending') { $v.restart = $true } "
        "} catch { $v.error = $_.Exception.Message }; $out += $v }; "
        "[Console]::Out.Write((@{provisioned = $true; features = $out} | "
        "ConvertTo-Json -Compress -Depth 3))"
    )


def parse_answer(stdout: str) -> list[FeatureView] | None:
    """The features' views, or None when the guest is not provisioned yet."""
    try:
        data = json.loads(stdout.strip())
        if not data["provisioned"]:
            return None
        items = data["features"]
        items = items if isinstance(items, list) else [items]   # PS 5.1 unwraps one
        return [FeatureView(name=i["name"], state=i["state"] or None,
                            enabled_now=bool(i["enabled_now"]),
                            restart=bool(i["restart"]), error=i["error"] or None)
                for i in items]
    except (ValueError, KeyError, TypeError) as exc:
        raise SyncError(f"unreadable guest answer {stdout.strip()!r}: {exc}") from exc


def apply(features, dry_run: bool):
    code, out, err = base.winrm("ps", command(features, dry_run), APPLY_TIMEOUT_S)
    if code != 0:
        raise SyncError(f"the guest call failed (exit {code}): {(err or out).strip()}")
    return parse_answer(out)


class Host:
    """The production seams, bundled so the tests can replace them."""
    domain_state = staticmethod(base.domain_state)
    domain_id = staticmethod(base.domain_id)
    apply = staticmethod(apply)


# --- State, and the decision -------------------------------------------------

def state_path() -> Path:
    return Path(os.environ.get(STATE_ENV) or STATE_DEFAULT)


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise SyncError(f"{state_path()} is unreadable ({exc}); remove it "
                        "to start over") from exc
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def notice(state: dict, args, key: str, level: str, message: str) -> None:
    """Log a waiting state once, when it begins: this runs every few minutes."""
    if args.dry_run:
        log(level, message)
    elif state.get("notice") != key:
        log(level, message)
        state["notice"] = key
        save_state(state)


def converge(args, host=Host) -> int:
    state = load_state()
    features = read_declaration()
    if features is None:
        notice(state, args, "none", "info",
               f"no {DECLARATION_NAME} under {declaration_path().parent}: desk is not "
               "installed, or declares nothing to set up in the guest")
        return OK
    wanted = list(features)
    domstate = host.domain_state()
    if domstate != "running":
        notice(state, args, f"off:{domstate}", "info",
               f"deferred: the guest is '{domstate}'; {', '.join(wanted)} is checked "
               "the next time it runs")
        return OK
    dom_id = host.domain_id()
    settled = state.get("settled") or {}
    if (not args.dry_run and settled.get("domain_id") == dom_id
            and settled.get("features") == wanted):
        return OK

    try:
        views = host.apply(features, args.dry_run)
    except GuestUnreachable as exc:
        notice(state, args, f"unreachable:{dom_id}", "info",
               f"deferred: the guest runs but WinRM does not answer yet ({exc})")
        return OK
    if views is None:
        notice(state, args, f"unprovisioned:{dom_id}", "info",
               "deferred: the guest is not provisioned yet (no PROVISION.done); "
               "nothing is enabled while provisioning runs")
        return OK

    by_name = {v.name: v for v in views}
    failed, pending = [], []
    for name in wanted:
        v = by_name.get(name)
        if v is None or v.error or v.state is None:
            why = (v.error if v else None) or "no report from the guest"
            log("error", f"{name}: cannot be read or enabled in the guest ({why})")
            failed.append(name)
        elif v.restart or v.state != "Enabled":
            pending.append(f"{name} ({v.state})")
        if v is not None and v.enabled_now:
            log("info", f"{name}: enabled in the guest (state now {v.state})")
        elif args.dry_run and v is not None and v.state not in ("Enabled", "EnablePending", None):
            log("info", f"dry run: {name} is {v.state}; would enable it")
    if failed:
        return NEEDS_HUMAN
    if args.dry_run:
        log("info", "dry run: nothing was changed")
        return OK
    if pending:
        notice(state, args, f"pending:{','.join(pending)}", "warning",
               f"{', '.join(pending)} takes effect at the guest's next restart (a wake "
               "from hibernation is not one); the guest is never restarted from here")
    elif state.get("notice") != "settled":
        log("info", f"the guest has {', '.join(wanted)} enabled (domain id {dom_id})")
        state["notice"] = "settled"
    state["settled"] = {"domain_id": dom_id, "features": wanted}
    save_state(state)
    return OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="read the guest's features and say what would be enabled")
    args = parser.parse_args(argv)
    try:
        return converge(args)
    except SyncError as exc:
        log("error", str(exc))
        return NEEDS_HUMAN


if __name__ == "__main__":
    sys.exit(main())
