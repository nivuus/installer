#!/usr/bin/env python3
"""Bring the guest's virtio-fs shares back after every wake, and keep them.

WHY THEY DIE (measured 2026-11-30, and on 2026-08-28 before it). The console
is hibernated (S4) by vm-idle-shutdown.sh and woken by `virsh start`. S4 ends
the QEMU process, so the wake runs a NEW QEMU and NEW virtiofsd processes
(host `ps` start times, "Client connected" in Windows-fs*-virtiofsd.log),
while Windows resumes its memory image and with it the four virtiofs.exe of
the previous boot, still Running with their old PIDs. Their FUSE session is
gone:
  * virtiofsd creates its inode table, root included, only when it answers
    FUSE_INIT (virtiofsd 1.13 passthrough `init()` -> open_root_node());
  * virtiofs.exe sends FUSE_INIT only from Start(), i.e. at service start or
    on a PnP device-interface ARRIVAL (virtio-win viofs/svc/virtiofs.cpp,
    DeviceNotificationCallback). It handles no power event;
  * a resume is not a PnP arrival: the viofs driver only gets D0Exit/D0Entry
    and re-creates its virtqueues there (viofs/pci/power.c).
So nothing ever opens a session on the new daemon. Win32_LogicalDisk still
lists E: to H:, but nothing opens through them (Test-Path G:\\ False,
Get-ChildItem "Cannot find drive" from WinRM; "ROM not found" from the couch
on 2026-08-29), the services keep saying Running, and no SCM or WinFsp
event is logged: the 35-shares.ps1
recovery actions never fire, because nothing exits. Restarting the service
is the remedy (Start() sends FUSE_INIT to the waiting daemon). The
2026-11-30 timeline: boot 14:28, hibernation 15:09, wake 15:14 (Kernel-Boot
27, boot type 0x2); host virtiofsd and QEMU born 15:14:38/40; guest
virtiofs.exe still the 14:28 PIDs, letters gone; no SCM or WinFsp event
until a manual Restart-Service at 15:24:42, after which the SAME virtiofsd
served the shares and a WinRM logon could read E:-H: again - so neither the host
side nor logon visibility was at fault. The fix that belongs upstream is a
re-INIT on resume in virtiofs.exe (virtio-win issue #1697 is about the same
D0Exit/D0Entry path, but about leaked requests, not this).

WHY FROM THE HOST. Every wake is a `virsh start`, which gives the domain a
new libvirt id: the host cannot miss one, whatever woke the guest. And the
fix reaches every console already provisioned through `nivuus update
console` alone, without touching the guest's files (a guest provisioned at
B1 never re-runs provisioning). The guest-side alternative, a task on the
resume event, would need an installer that cannot use the Console share
(dead exactly then) and could not be exercised here.

WHAT A PASS DOES (nivuus-guest-share-heal.timer, every 30 s):
  1. the domain must be running; otherwise nothing, logged once.
  2. contact the guest only when this boot of it (its domain id) has not
     been seen healthy yet, or RECHECK_S after the last look: a share lost
     for another reason (docs/console-dettes.md, C6, an occurrence never
     tied to a hibernation) is found within minutes, and a session is not
     probed every 30 s.
  3. one WinRM call reads ONE directory entry through every declared share
     (real I/O, not the service state: the service lies) - share-heal.ps1.
     WinRM not answering yet (the guest is resuming): deferred.
  4. every share that does not answer, and only those, gets its service
     restarted; a healthy share keeps its open handles (a game on F:, a
     save on H:). The guest waits, bounded, for the letters to answer again.
  5. each outcome is one journal line; a share still dead is an error and
     the unit fails, retried at the next RECHECK_S.

Exit status: 0 when the shares answer or the guest is not there to ask;
1 when a share stays dead, or something needs a human.

Usage: share_heal.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import share_heal_guest as guest  # noqa: E402

STATE_ENV = "NIVUUS_SHARE_HEAL_STATE"
STATE_DEFAULT = "/var/lib/nivuus/guest-share-heal.json"
RECHECK_S = 300

OK = 0
NEEDS_HUMAN = 1


def log(level: str, message: str) -> None:
    """One journal line; <N> is the syslog priority journald reads."""
    prefix = {"error": "<3>", "warning": "<4>", "info": "<6>"}[level]
    print(f"{prefix}share-heal: {message}", flush=True)


def state_path() -> Path:
    return Path(os.environ.get(STATE_ENV) or STATE_DEFAULT)


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise guest.SyncError(f"{state_path()} is unreadable ({exc}); remove it "
                              "to start over") from exc
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def notice(state: dict, key: str, level: str, message: str) -> None:
    """Log a waiting state once, when it begins: a console rests hibernated
    most of its life, and this runs every 30 s."""
    if state.get("notice") != key:
        log(level, message)
        state["notice"] = key
        save_state(state)


def letters(views, shares) -> str:
    by_tag = {s.tag: s.letter for s in shares}
    return ", ".join(f"{v.tag} ({by_tag.get(v.tag, '?')}:)" for v in views)


def heal(args, host=guest.Host, now=time.time) -> int:
    state = load_state()
    domstate = host.domain_state()
    if domstate != "running":
        notice(state, f"off:{domstate}", "info",
               f"the guest is '{domstate}': its shares are checked when it runs")
        return OK
    dom_id = host.domain_id()
    seen = state.get("checked") or {}
    if (not args.dry_run and seen.get("domain_id") == dom_id
            and now() - float(seen.get("at", 0)) < RECHECK_S):
        # Not looked at again yet; a share left dead keeps the unit failed
        # until a later look finds it answering.
        return NEEDS_HUMAN if state.get("failed") else OK

    shares = host.shares()
    if not shares:
        notice(state, "no-shares", "info",
               "the domain declares none of the console's virtio-fs shares: nothing to watch")
        return OK
    try:
        views = host.probe(shares)
    except guest.GuestUnreachable as exc:
        notice(state, f"unreachable:{dom_id}", "info",
               f"deferred: the guest runs but WinRM does not answer yet ({exc})")
        return OK

    dead = [v for v in views if not v.ok]
    first_look = seen.get("domain_id") != dom_id
    if not dead:
        if first_look or state.get("failed"):
            log("info", f"all shares answer: {letters(views, shares)} (domain id {dom_id})")
        if not args.dry_run:
            state.update(checked={"domain_id": dom_id, "at": now()}, failed=None, notice=None)
            save_state(state)
        return OK

    orphans = [v for v in dead if v.service is None]
    restartable = [v for v in dead if v.service is not None]
    for v in orphans:
        log("error", f"{v.tag}: the share does not answer ({v.error}) and the guest has "
                     f"no {guest.SERVICE_PREFIX}{v.tag} service to restart; "
                     "provisioning (35-shares.ps1) creates it")
    if not restartable:
        return finish(args, state, dom_id, now, dead)
    for v in restartable:
        log("warning", f"{v.tag}: the share does not answer ({v.error}) while its "
                       f"service says {v.service}; restarting {guest.SERVICE_PREFIX}{v.tag}")
    if args.dry_run:
        log("info", "dry run: nothing was restarted")
        return OK
    try:
        after = host.repair(shares, [v.tag for v in restartable])
    except guest.GuestUnreachable as exc:
        # Hibernated or rebooting mid-repair: the next pass looks again.
        notice(state, f"unreachable:{dom_id}", "info",
               f"deferred: WinRM stopped answering during the restart ({exc})")
        return OK
    by_tag = {v.tag: v for v in after}
    still = []
    for v in restartable:
        now_view = by_tag.get(v.tag)
        if now_view is not None and now_view.ok:
            log("info", f"{v.tag}: restored after the service restart")
        else:
            why = (now_view.restart_error or now_view.error) if now_view else "no report"
            log("error", f"{v.tag}: still does not answer after the restart ({why})")
            still.append(v)
    return finish(args, state, dom_id, now, orphans + still)


def finish(args, state, dom_id, now, failed) -> int:
    """Record this look; failed shares are looked at again in RECHECK_S."""
    if not args.dry_run:
        state.update(checked={"domain_id": dom_id, "at": now()},
                     failed=[v.tag for v in failed] or None, notice=None)
        save_state(state)
    return NEEDS_HUMAN if failed else OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="probe and say what would be restarted; change nothing")
    args = parser.parse_args(argv)
    try:
        return heal(args)
    except guest.SyncError as exc:
        log("error", str(exc))
        return NEEDS_HUMAN


if __name__ == "__main__":
    sys.exit(main())
