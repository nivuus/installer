#!/usr/bin/env python3
"""Bring the desk agent of an already provisioned guest to what the host wants.

What it wants is a BUNDLE (agent_bundle.py): desk's published agent.exe, and,
once desk has enrolled the agent, this repository's run-agent.ps1 with the
agent-env.psd1 rendered from desk's environment file (the platform's port
and the enrolment secret, agent_identity.py). The same pass owns retention
in C:\\nivuus\\agent: every other "<part>.<suffix>" is removed (update-agent.ps1).

desk owns agent.exe and publishes it with a manifest under
/opt/nivuus/desk/agent (console/desk_agent.py reads it). Provisioning
(provision/40-agent.ps1) copies it into the guest ONCE; nothing else ever
did, so a guest provisioned before a desk release kept its old agent
forever. This is the step that converges it, and it belongs to console, not
to desk: the guest, its file layout, its scheduled task, its WinRM access,
its shares and its power cycle (hibernation, wake) are all this package's.
desk only publishes; console consumes at the point of use, as it already
does when it stages a payload.

WHEN it runs (console/host/systemd/nivuus-guest-agent-sync.*):
  * a path unit on the manifest, so a desk release is delivered within
    seconds when the guest is up - an accelerator only;
  * a timer, every few minutes, which is what guarantees convergence: the
    guest is hibernated most of its life, and `nivuus update desk` usually
    runs while it is. A pass that finds it off says DEFERRED in the journal
    and the next tick tries again. Ticks are cheap: virsh, then nothing at
    all when the state file already records this binary for this boot of
    the guest (see below).

WHAT a pass does, in order:
  1. read the publication. No desk: nothing to deliver. No manifest while
     desk is installed: desk is publishing (it removes the manifest before
     renaming the new binary in), DEFERRED. A manifest whose binary does not
     match: refused.
  2. the domain must be running, else DEFERRED.
  3. a binary held after a failure (rolled back, refused) is not retried
     until desk publishes another one, or --retry. It fails loudly once.
     A refusal, an unhealthy agent, a guest call that never answered or an
     exit code the script never gives is held for this boot of the guest.
  4. already confirmed for this boot of the guest (libvirt domain id): done,
     without contacting the guest.
  5. probe the guest over WinRM: its agent's sha256, whether it runs,
     whether a Moonlight session is live, whether the share is mounted.
     Unreachable: DEFERRED.
  6. same sha256 and running: record it, done.
  7. FIRST CONTACT GATES. On a guest this mechanism has never confirmed, an
     agent that differs from the publication was put there by something
     else (provisioning of an older payload, or a hand). Replacing it is the
     operator's call once: `agent_sync.py --adopt`. The launcher and the
     rest of the directory (retention) have a gate of their own, for the
     same reason: until 2026-11-30 the production launcher was edited by
     hand. One --adopt opens both; from then on changes flow on their own.
  8. a Moonlight session in progress: DEFERRED (restarting the agent would
     disturb it).
  9. stage the binary and update-agent.ps1 on the Console share, run the
     script in the guest (one transaction there: verify, stop, swap, start,
     health probe, roll back), and record its outcome.

A desk SESSION (not Moonlight) has no signal the host can read, so a
deferred update applied when the guest comes back up can cut a desk session
that started in between. When the update follows `nivuus update desk`
directly, desk's own activation has just restarted the platform, which
already closed every desk session.

ONE PASS AT A TIME on the host (agent_sync_lock.py): the unit and a pass
run by hand share the staging directory and the state file, and
update-agent.ps1's mutex only covers the guest. A pass that finds another
one running does nothing and says DEFERRED.

Exit status: 0 when the guest is in sync, updated, or legitimately waiting
(deferred, held, awaiting adoption, another pass running); 1 when something
needs a human (refused, rolled back, rollback failed, an unexpected error,
a --reject that could not run).

Waiting states (deferred, held, awaiting adoption) are logged once, when
they begin, not at every tick.

After a release, the owner checks what the probe cannot see (capture,
audio, microphone, gamepad). `--reject` holds that binary for good and puts
agent.exe.previous back in the guest.

Usage: agent_sync.py [--dry-run] [--adopt] [--retry] [--reject]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import desk_agent  # noqa: E402
import agent_bundle  # noqa: E402
import agent_sync_guest as guest  # noqa: E402
import agent_sync_lock  # noqa: E402

STATE_ENV = "NIVUUS_AGENT_SYNC_STATE"
STATE_DEFAULT = "/var/lib/nivuus/guest-agent-sync.json"

# update-agent.ps1's exit codes.
GUEST_UPDATED = 0
GUEST_ALREADY = 10
GUEST_DEFERRED = 20
GUEST_REFUSED = 30
GUEST_ROLLED_BACK = 40
GUEST_UNHEALTHY = 50

OK = 0
NEEDS_HUMAN = 1


def log(level: str, message: str) -> None:
    """One journal line. The <N> prefix is the syslog priority journald
    reads from a service's stdout (SyslogLevelPrefix=, on by default)."""
    prefix = {"error": "<3>", "warning": "<4>", "info": "<6>"}[level]
    print(f"{prefix}agent-sync: {message}", flush=True)


def state_path() -> Path:
    return Path(os.environ.get(STATE_ENV) or STATE_DEFAULT)


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise guest.SyncError(f"{state_path()} is unreadable ({exc}); remove it "
                              "to start over (the next pass re-reads the guest)") from exc
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_publication():
    """(PublishedAgent | None, deferred reason | None). Raises SyncError."""
    manifest = desk_agent.agent_dir() / desk_agent.MANIFEST_NAME
    try:
        published = desk_agent.published_agent()
    except desk_agent.DeskAgentError as exc:
        if not manifest.exists():
            return None, f"no manifest at {manifest} yet ({exc})"
        raise guest.SyncError(str(exc)) from exc
    if published is not None:
        try:
            desk_agent.verify(published)
        except desk_agent.DeskAgentError as exc:
            raise guest.SyncError(str(exc)) from exc
    return published, None


CLI = "python3 /opt/nivuus-packages/console/guest/agent_sync.py"


def record(state: dict, key: str, dom_id: str, directory: bool = False) -> None:
    """`key` is the bundle's (agent_bundle.Bundle.key). `directory`: this
    pass delivered the launcher too, so the whole agent directory is this
    host's from now on (see the second adoption gate in sync())."""
    state["adopted"] = True
    if directory:
        state["adopted_directory"] = True
    state["guest"] = {"bundle": key, "domain_id": dom_id}
    state.pop("held", None)
    state.pop("notice", None)
    save_state(state)


def hold(state: dict, sha256: str, dom_id: str | None, outcome: str, detail: str) -> None:
    """Never push this binary again: across reboots when dom_id is None, for
    this boot of the guest only otherwise. Forgets the confirmation, so a
    later pass reads the guest again instead of trusting the cache."""
    state["held"] = {"bundle": sha256, "domain_id": dom_id,
                     "outcome": outcome, "detail": detail}
    state.pop("guest", None)
    state.pop("notice", None)
    save_state(state)


def notice(state: dict, args, key: str, level: str, message: str) -> int:
    """Log a waiting state ONCE, when it begins, not at every timer tick: a
    console rests hibernated most of its life, and a line every five
    minutes would bury the one that matters. Returns OK."""
    if args.dry_run:
        log(level, message)
        return OK
    if state.get("notice") != key:
        log(level, message)
        state["notice"] = key
        save_state(state)
    return OK


def held_reason(state: dict, sha256: str, dom_id: str) -> str | None:
    held = state.get("held")
    if not isinstance(held, dict) or held.get("bundle") != sha256:
        return None
    if held.get("domain_id") not in (None, dom_id):
        return None
    return (f"desk's agent bundle {sha256} is held after '{held.get('outcome')}' "
            f"({held.get('detail')}); it is retried when desk publishes another "
            f"binary, or with `{CLI} --retry`")


def run_in_guest(host, state, bundle, dom_id, rollback=False, prune=False,
                 parts=()):
    """Stage, run update-agent.ps1, unstage. A guest call that times out or
    fails on the way is held for this boot: its outcome is unknown, and
    replaying a stop/swap every five minutes would be worse than waiting."""
    published = bundle.published
    staged = host.stage(published, host.share_source(),
                        with_binary=not (rollback or prune), bundle=bundle,
                        parts=() if (rollback or prune) else parts)
    try:
        code, output = host.run_update(staged, published, rollback=rollback,
                                       prune=prune)
    except guest.SyncError as exc:
        if not prune:
            hold(state, bundle.key, dom_id, "no answer", str(exc))
        raise
    finally:
        host.unstage(staged)
    for line in output.splitlines():
        if line.strip():
            log("info", f"guest: {line.strip()}")
    result = next((line for line in reversed(output.splitlines())
                   if line.startswith("RESULT ")), f"RESULT (none) exit {code}")
    return code, result


def wanted_bundle(published) -> agent_bundle.Bundle:
    try:
        return agent_bundle.wanted(published)
    except agent_bundle.BundleError as exc:
        raise guest.SyncError(str(exc)) from exc


def prune(host, state, bundle, dom_id, strays) -> int:
    """Retention on a guest already in sync: update-agent.ps1 -Prune removes
    every stray "<part>.<suffix>" (agent_bundle.STRAY_PATTERN). A failure
    here never holds the bundle: the agent itself is fine."""
    log("info", f"retention: removing {', '.join(strays)} from {guest.GUEST_AGENT_DIR}")
    code, result = run_in_guest(host, state, bundle, dom_id, prune=True)
    if code == GUEST_UPDATED:
        log("info", f"retention done: {result}")
        return OK
    log("error", f"retention did not complete (exit {code}): {result}")
    return NEEDS_HUMAN


def reject(args, host, state, published) -> int:
    """The operator found the delivered agent broken in a way the health
    probe cannot see (capture, audio, microphone, gamepad). Hold it for good,
    then put agent.exe.previous back if the guest runs it."""
    want = published.sha256
    hold(state, wanted_bundle(published).key, None, "rejected by the operator",
         f"desk {published.desk_version}")
    log("warning", f"desk {published.desk_version} ({want}) is held: it will not be "
                   "delivered again until desk publishes another binary")
    if host.domain_state() != "running":
        log("warning", "the guest is not running: start it and run --reject again to "
                       "roll its agent back")
        return NEEDS_HUMAN
    view = host.probe_guest()
    if view.sha256 != want:
        log("info", f"the guest runs {view.sha256}, not the rejected binary: nothing to roll back")
        return OK
    code, result = run_in_guest(host, state, wanted_bundle(published),
                                host.domain_id(), rollback=True)
    if code == GUEST_ROLLED_BACK:
        log("info", f"rolled back: {result}")
        return OK
    log("error", f"the rollback did not complete (exit {code}): {result}")
    return NEEDS_HUMAN


def sync(args, host=guest.Host) -> int:
    """One pass, under the host-wide lock (agent_sync_lock.py). A pass that
    finds another one running touches nothing, the state file included: a
    plain pass or a dry run is a waiting state (OK, the timer comes back);
    --reject, which no tick replays, needs the operator to run it again."""
    try:
        with agent_sync_lock.exclusive() as held:
            if held:
                return converge(args, host)
    except agent_sync_lock.LockError as exc:
        raise guest.SyncError(str(exc)) from exc
    flags = [f"--{name.replace('_', '-')}" for name in ("adopt", "retry", "reject")
             if getattr(args, name)]
    log("warning" if flags else "info", "deferred: another agent-sync run is in progress on this host "
                f"(lock {agent_sync_lock.lock_path()}); nothing was done"
                + (f", {' '.join(flags)} was not applied: run it again once that "
                   "run has ended" if flags else ""))
    return NEEDS_HUMAN if args.reject else OK


def converge(args, host) -> int:
    state = load_state()
    published, waiting = read_publication()
    if waiting:
        return notice(state, args, "unpublished", "info",
                      f"deferred: desk is installed but its agent is not published: {waiting}")
    if published is None:
        return notice(state, args, "no-desk", "info",
                      "desk is not installed: no agent to deliver to the guest")
    what = f"desk {published.desk_version} ({published.sha256})"
    if args.reject:
        return reject(args, host, state, published)
    bundle = wanted_bundle(published)
    want = bundle.key

    domstate = host.domain_state()
    if domstate != "running":
        return notice(state, args, f"off:{domstate}:{want}", "info",
                      f"deferred: the guest is '{domstate}'; {what} is delivered the "
                      "next time it runs")
    dom_id = host.domain_id()

    if args.retry:
        state.pop("held", None)
    reason = held_reason(state, want, dom_id)
    if reason:
        return notice(state, args, f"held:{want}:{dom_id}", "warning", reason)
    seen = state.get("guest") or {}
    if seen.get("bundle") == want and seen.get("domain_id") == dom_id and not args.dry_run:
        return OK

    try:
        view = host.probe_guest()
    except guest.GuestUnreachable as exc:
        return notice(state, args, f"unreachable:{dom_id}", "info",
                      f"deferred: the guest is running but WinRM does not answer yet ({exc})")

    parts = bundle.differing(view)
    owns_directory = bool(state.get("adopted_directory") or args.adopt)
    if not parts and view.running:
        if not args.dry_run:
            record(state, want, dom_id, directory=bundle.manages_launcher)
        log("info", f"in sync: the guest runs {what}"
                    + (" with this host's launcher" if bundle.manages_launcher else ""))
        if not view.strays:
            return OK
        if args.dry_run:
            log("info", f"dry run: retention would remove {', '.join(view.strays)}")
            return OK
        if not owns_directory:
            return notice(state, args, f"strays:{dom_id}", "info",
                          f"retention waits: {len(view.strays)} stray file(s) in "
                          f"{guest.GUEST_AGENT_DIR}; `{CLI} --dry-run` lists them, "
                          f"`{CLI} --adopt` lets this host remove them")
        return prune(host, state, bundle, dom_id, view.strays)
    if view.sha256 is None:
        return notice(state, args, f"unprovisioned:{dom_id}", "info",
                      f"deferred: the guest has no {guest.GUEST_AGENT_EXE} yet; "
                      "provisioning installs it")
    if view.sha256 != published.sha256 and not state.get("adopted") and not args.adopt:
        return notice(state, args, f"adopt:{view.sha256}:{want}", "warning",
                      f"awaiting adoption: the guest's agent is {view.sha256}, desk "
                      f"published {what}, and this host has never managed that "
                      f"guest's agent. Run `{CLI} --dry-run`, then `{CLI} --adopt` "
                      "once to let it")
    launcher_parts = [p for p in parts if p != "agent.exe"]
    if launcher_parts and not owns_directory:
        return notice(state, args, f"adopt-dir:{want}", "warning",
                      f"awaiting adoption: the guest's {' and '.join(launcher_parts)} "
                      "differ from what this host renders and were never delivered "
                      f"by it (a hand-edited launcher?). Run `{CLI} --dry-run`, then "
                      f"`{CLI} --adopt` once to let it")
    if view.streaming:
        return notice(state, args, f"streaming:{dom_id}", "info",
                      f"deferred: a Moonlight session is in progress ({view.streaming})")
    if not view.share:
        return notice(state, args, f"noshare:{dom_id}", "info",
                      f"deferred: the Console share is not mounted in the guest "
                      f"({guest.SHARE_LETTER}:); nivuus-guest-share-heal.service "
                      "restores it after a wake, and the next pass delivers")

    action = (f"replace {', '.join(parts)} with those of {what}" if parts
              else "start it")
    if args.dry_run:
        log("info", f"dry run: would {action}; nothing was changed")
        if view.strays:
            log("info", f"dry run: retention would remove {', '.join(view.strays)}")
        return OK

    if args.adopt:
        state["adopted"] = True
        state["adopted_directory"] = True
        save_state(state)
    log("info", f"updating: {action}")
    code, result = run_in_guest(host, state, bundle, dom_id, parts=parts)

    if code in (GUEST_UPDATED, GUEST_ALREADY):
        record(state, want, dom_id, directory=bundle.manages_launcher)
        log("info", f"done: {result}")
        return OK
    if code == GUEST_DEFERRED:
        state.pop("notice", None)
        save_state(state)
        log("info", f"deferred by the guest: {result}")
        return OK
    if code == GUEST_ROLLED_BACK:
        hold(state, want, None, "rolled-back", result)
        log("error", f"{what} was rolled back: {result}. To retry it: `{CLI} --retry`")
        return NEEDS_HUMAN
    outcome = {GUEST_REFUSED: "refused", GUEST_UNHEALTHY: "unhealthy"}.get(
        code, f"exit {code}")
    hold(state, want, dom_id, outcome, result)
    log("error", f"the guest update ended '{outcome}': {result}. It is not retried "
                 f"during this boot of the guest; `{CLI} --retry` forces it")
    return NEEDS_HUMAN


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="probe and say what would be done; change nothing")
    parser.add_argument("--adopt", action="store_true",
                        help="let this host replace an agent it never installed")
    parser.add_argument("--retry", action="store_true",
                        help="retry a binary held after a failure")
    parser.add_argument("--reject", action="store_true",
                        help="hold the published binary for good and roll the guest "
                             "back to agent.exe.previous")
    args = parser.parse_args(argv)
    try:
        return sync(args)
    except guest.SyncError as exc:
        log("error", str(exc))
        return NEEDS_HUMAN


if __name__ == "__main__":
    sys.exit(main())
