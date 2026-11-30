#!/usr/bin/env python3
# The program of nivuus-guest-ready.service. It keeps the decision - the
# classification, its persisted state and main(), where the
# timer only stops once the media-less redefinition has ACTUALLY succeeded -
# and imports the probes from the guest_ready_* modules installed beside it
# (console/hooks/install.py, HOST_MODULES): guest_ready_domain (libvirt and
# the neighbour table), guest_ready_marker (WinRM reads of the guest),
# guest_ready_media (the install media) and guest_ready_package (the package
# tree read at run time). Every public name they define is re-exported here.

"""Classify the Windows guest's provisioning state and log it to the journal.

activate.py's 'start' step launches Windows Setup and returns immediately -
it does not wait for Setup to finish, which can take the better part of an
hour. Without this watch, "installation en cours" and "a echoue" are
indistinguishable: both look, from the host, like a running domain it
cannot yet talk to - for an hour, then forever.

THE SIGNAL IS NOT INVENTED, but it changed on 2026-08-26 and this module
used to still describe the old one. Port 5985 (WinRM) is no longer the
witness: console/guest/provision/00-bootstrap.ps1 now opens it at the FIRST
stage, deliberately - a closed port used to fail exactly where it mattered,
when a later stage threw, 99-marker.ps1 was never reached, and the only
remote door into the guest stayed shut precisely when something needed
looking at. "5985 reachable" therefore now only means the guest is alive
enough to accept a command - never that provisioning finished.

The real witness is the file 99-marker.ps1 writes as its very last act:
C:\\nivuus\\state\\PROVISION.done, stamped with the payload's own
provision_version (see console/guest/payload.py's PROVISION_VERSION). This
script reads that file over WinRM - through console/guest/winrm_exec.py,
the same tool console/guest/testdomain.py's _marker_present() already uses
for the identical reason - and checks its version, never its mere
presence: a rebuild boots a disk that can still carry the PREVIOUS run's
marker, so presence alone would declare a console ready before its own
installation had begun. See marker_says_ready() and read_marker() in
guest_ready_marker.py.

Four states, not three, because "not started" and "installation en cours"
call for opposite operator reactions (go look at the libvirt hooks, versus
just wait) and nothing distinguished them before this script existed:

  NOT_STARTED - the domain is not 'running': it never started, or it
                stopped/crashed. Look at the libvirt hooks/journal.
  INSTALLING  - the domain is running, the current-version marker is not
                there yet (WinRM unreachable, marker absent, or a stale
                version), and not for unreasonably long yet.
  FAILED      - the domain is running and either the guest recorded a
                failure (a current PROVISION.failed, named with its stage
                and error) or the current-version marker is still missing
                past INSTALL_TIMEOUT_S. Logged once; the watch then keeps
                looking every FAILED_RECHECK_S, so a late PROVISION.done
                still leads to READY and the redefinition below.
  OUTDATED    - the guest finished provisioning, but with an OLDER payload
                (its marker carries another provision_version), and the
                domain carries no install media: no installation is in
                progress, so none can ever end. Waiting would only turn it
                into a FAILED two hours later - which is what the production
                console showed on 2026-11-30, marker B1 against B4, its
                timer re-armed by every `nivuus update console`. Said once,
                the timer stops, nothing is redefined (debt C7).
  READY       - the marker carries the CURRENT provision_version. This
                overrides everything else: a guest that has finished
                provisioning IS ready, even if it took longer than
                INSTALL_TIMEOUT_S. The clock only measures a reasonable
                delay, never a hard deadline.

On READY, this script also redefines the domain WITHOUT the two install
media (the official Windows ISO and the answer ISO guest_steps.py's
'define' step attached to boot Setup) - see redefine_steady_state(). A
console that reboots still carrying either medium risks re-running Windows
Setup instead of booting the installed system. Redefining a domain that is
currently running does not disturb it: `virsh define`'s own manual page
says so plainly - "If domain is already running, the changes will take
effect on the next boot" - and this script never calls `virsh start`
itself, so the domain that keeps running is the one Setup is still inside
of, or has already finished configuring; only the NEXT start reads the new,
media-less definition.

That redefinition passes --keyed-varstore, not just --replace. Without it,
domain.py's guard_fresh_varstore() refuses ANY existing NVRAM varstore
unconditionally - and by READY, the varstore always already exists, because
our own earlier `define --windows-iso ... --unattend-iso ...` step is what
created it. --keyed-varstore asserts exactly that: this varstore is not the
stale, pre-Secure-Boot leftover the guard exists to catch, it is the one
THIS package's own pipeline created, already keyed, a short while ago. See
guard_fresh_varstore()'s docstring in domain.py for the full argument.

Once that redefinition has succeeded, the answer ISO has no reader left and
is DELETED from the host (remove_answer_iso()): it carries the product key,
the administrator password and the Apollo password in clear, and it is owned
by the qemu user so the guest could open it. Deleting it earlier would break
a Setup still reading it; never deleting it left those secrets on disk for
the life of the console. guest_steps.py's `build` predicate reads "no ISO
and a media-less domain" as done, so nothing rebuilds it.

Consequently the timer does NOT stop on READY alone - only once the
redefinition has actually succeeded and the ISO is gone. Stopping on READY unconditionally
would mean a redefinition that fails once (a transient libvirt hiccup, disk
full, anything) never gets retried, and the domain keeps its install media
forever - the exact failure this whole mechanism exists to prevent. See
main()'s READY branch.

The IP-discovery method is the host's own neighbour table, keyed by the
domain's MAC address (see find_guest_ip()) - NOT virsh domifaddr, which
cannot ever answer on this topology.
Measured on the running production VM (2026-08-28): `--source agent` fails
(the domain declares no <channel>, so no guest agent ever answers),
`--source lease` and `--source arp` both return empty tables, and `virsh
net-list --all` declares no libvirt network at all - the domain sits on an
externally managed bridge, not a libvirt one with a lease file of its own.
handle-vm-start.sh carried the same defect until 2026-10-19: every cold
start waited 180 s for an address that never came and exited 1, after
started/begin/rules.sh had already installed the forward-ports. It no longer
looks the address up at all.

Deployed to /usr/local/sbin/ by console/hooks/install.py, armed (as a timer
only - nivuus-guest-ready.service carries no [Install] section of its own,
matching vm-idle-shutdown.{service,timer}) by console/hooks/activate.py.
The timer self-stops once a TERMINAL state is reached: FAILED unconditionally,
READY only once the media-less redefinition has succeeded - see main().
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

# Executed as /usr/local/sbin/guest-ready-watch.py, this file's directory is
# already sys.path[0]; loaded by path (importlib, as the suites do), it is not.
# The guest_ready_* modules sit beside it in both cases.
_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from guest_ready_domain import (  # noqa: E402
    PORT_PROBE_TIMEOUT_S, VM_NAME, WINRM_PORT, find_guest_ip, probe_port,
    query_definition, query_domstate, query_dumpxml, query_neigh)
from guest_ready_marker import (  # noqa: E402
    _WINRM_CLIENT_FAILURE_PREFIXES, _WINRM_UNREACHABLE_PREFIXES, AUTH_REFUSED,
    FAILURE_NAME, MARKER_PATH, PROTOCOL_ERROR, STATE_DIR_GUEST, WINRM_EXEC,
    WinrmClientFailure, marker_says_ready, read_marker,
    read_provisioning_state, provisioning_failure)
from guest_ready_media import (  # noqa: E402
    ANSWER_ISO_NAME, answer_iso_paths, carries_no_install_media,
    outdated_version, redefine_steady_state, remove_answer_iso)
from guest_ready_package import (  # noqa: E402
    DOMAIN_PY, expected_provision_version, guest_module)

# Re-exported: the suites and the docs reach these names on this module.
__all__ = [
    "PORT_PROBE_TIMEOUT_S", "VM_NAME", "WINRM_PORT", "find_guest_ip",
    "probe_port", "query_definition", "query_domstate", "query_dumpxml",
    "query_neigh",
    "_WINRM_CLIENT_FAILURE_PREFIXES", "_WINRM_UNREACHABLE_PREFIXES",
    "AUTH_REFUSED", "FAILURE_NAME", "MARKER_PATH", "PROTOCOL_ERROR",
    "STATE_DIR_GUEST", "WINRM_EXEC", "WinrmClientFailure", "marker_says_ready",
    "read_marker", "read_provisioning_state", "provisioning_failure",
    "ANSWER_ISO_NAME", "answer_iso_paths", "carries_no_install_media",
    "outdated_version", "redefine_steady_state", "remove_answer_iso",
    "DOMAIN_PY", "expected_provision_version", "guest_module",
    "INSTALL_TIMEOUT_S", "FAILED_RECHECK_S", "STATE_DIR", "STATE_PATH",
    "NOT_STARTED", "INSTALLING", "FAILED", "READY", "OUTDATED",
    "TERMINAL_STATES", "classify", "load_state", "save_state", "stop_self",
    "main",
]

# "a reasonable delay" per the task this script implements: long enough
# that a normal unattended LTSC install (including the reboots driver
# installs cause) is never mistaken for a failure, short enough that a
# genuinely stuck install is reported well before an operator would
# otherwise notice on their own.
INSTALL_TIMEOUT_S = 2 * 3600

# Once FAILED, the watch does not stop: a stage can still succeed after a
# reboot resumes the sequence, and the steady-state redefinition must follow
# a late PROVISION.done. It looks again at this slower pace instead of every
# timer tick.
FAILED_RECHECK_S = 30 * 60

STATE_DIR = "/var/lib/nivuus"
STATE_PATH = os.path.join(STATE_DIR, "guest-ready-state.json")


NOT_STARTED = "not_started"
INSTALLING = "installing"
FAILED = "failed"
READY = "ready"
OUTDATED = "outdated"
TERMINAL_STATES = frozenset({FAILED, READY, OUTDATED})


def classify(*, domstate: str, ready: bool, elapsed_s: float,
             failed: bool = False) -> str:
    """The four-way split. See the module docstring for what each means.

    ready wins over everything, INCLUDING elapsed_s past the timeout: a
    guest whose current-version marker is there IS a provisioned guest,
    however long it took to get there - the clock only distinguishes
    "still waiting" from "give up waiting and say so", it never overrides
    a guest that has actually finished.

    `failed` is the guest's own word (a current PROVISION.failed, see
    provisioning_failure()): FAILED at once, without waiting for the clock.
    """
    if ready:
        return READY
    if domstate != "running":
        return NOT_STARTED
    if failed or elapsed_s >= INSTALL_TIMEOUT_S:
        return FAILED
    return INSTALLING


def load_state(path: str = STATE_PATH) -> dict:
    """Whatever was recorded, or {} on any error - a missing/corrupt state
    file must read as "never seen this domain running before", never
    raise: this script runs unattended off a timer."""
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh)
    os.replace(tmp, path)


def stop_self(run=subprocess.run) -> None:
    """Stop the timer that re-triggers this script - there is nothing left
    to learn once a terminal state is reached. Best-effort: if systemctl
    cannot be reached, the next probe just finds the same terminal state
    again and tries to stop it again."""
    run(["systemctl", "stop", "nivuus-guest-ready.timer"],
       capture_output=True, text=True)


def _marker_detail(marker_text: str | WinrmClientFailure | None,
                   expected: str) -> str:
    """A short French phrase explaining WHY the guest is not ready yet -
    WinRM unreachable, marker absent, or marker present but stale - the
    three causes classify() collapses into a single INSTALLING/FAILED
    state but that an operator reading the journal still needs told apart.
    """
    if marker_text is None:
        return f"WinRM injoignable sur le port {WINRM_PORT}"
    if isinstance(marker_text, WinrmClientFailure):
        if marker_text.cause == AUTH_REFUSED:
            return ("WinRM authentication refused by the guest - check the "
                    f"admin password file ({marker_text.detail})")
        return f"WinRM protocol error ({marker_text.detail})"
    if not marker_text.strip():
        return f"temoin absent ({MARKER_PATH})"
    return f"temoin present mais pas a la version {expected}"


def main(*, domstate_fn=None, ip_fn=None, probe_fn=None, marker_fn=None,
         failure_fn=None, version_fn=None, redefine_fn=None, stop_fn=None,
         state_path: str | None = None, now_fn=None, dumpxml_fn=None,
         unlink_fn=None) -> int:
    domstate_fn = domstate_fn or query_domstate
    ip_fn = ip_fn or find_guest_ip
    probe_fn = probe_fn or probe_port
    marker_fn = marker_fn or read_marker
    failure_fn = failure_fn or read_provisioning_state
    version_fn = version_fn or expected_provision_version
    redefine_fn = redefine_fn or redefine_steady_state
    stop_fn = stop_fn or stop_self
    now_fn = now_fn or time.time
    # The PERSISTENT definition: both media questions below are about what
    # is defined, never about what the running instance was booted with
    # (see guest_ready_domain.query_definition).
    dumpxml_fn = dumpxml_fn or query_definition
    unlink_fn = unlink_fn or os.unlink
    state_path = state_path or STATE_PATH

    state = load_state(state_path)
    domstate = domstate_fn()
    is_running = domstate == "running"
    now = now_fn()

    if not is_running:
        # The domain is not (or no longer) running: whatever elapsed clock
        # was being kept no longer means anything - the next time it starts
        # running is a fresh attempt.
        #
        # A resting VM is the NOMINAL state, not an anomaly - most of a
        # console's life is spent shut off or hibernated between sessions,
        # once provisioning finished cleanly long ago. Logging this line on
        # every tick (this timer runs every 2 minutes, see
        # host/systemd/nivuus-guest-ready.timer) would mean permanent,
        # unbounded noise on a console that is doing perfectly well - so it
        # is printed once, on the transition INTO not-running, and then
        # stays silent for as long as that stays true. already_reported is
        # read from the state THIS run loaded, before it gets overwritten
        # below - a domain that starts running again drops the whole dict
        # (see the running branch's own save_state call), so the flag
        # naturally reappears absent the next time it stops, and the line
        # is printed again: a genuine transition is still worth a line, only
        # the repeat of an unchanged rest is not.
        already_reported = bool(state.get("not_started_reported"))
        save_state(state_path, {"not_started_reported": True})
        if not already_reported:
            label = domstate or "injoignable"
            print(f"guest-ready: domaine {VM_NAME!r} non actif (etat={label!r}) "
                 "- installation non demarree, voir les hooks libvirt")
        return 0

    first_running_at = state.get("first_running_at")
    if not isinstance(first_running_at, (int, float)):
        first_running_at = now
    elapsed = now - first_running_at

    # Already FAILED: look again at the slower FAILED_RECHECK_S pace only.
    previous = state.get("classification")
    last_probe_at = state.get("last_probe_at")
    if (previous == FAILED and isinstance(last_probe_at, (int, float))
            and now - last_probe_at < FAILED_RECHECK_S):
        return 0

    ip = ip_fn()
    # The TCP probe is a cheap pre-check: reading the marker means opening
    # a real WinRM session, worth skipping when the port is not even open.
    marker_text = marker_fn(ip) if ip and probe_fn(ip) else None
    expected = version_fn()
    ready = (isinstance(marker_text, str)
             and marker_says_ready(marker_text, expected))
    # The guest answered but is not done: did it record a failure itself?
    failure = (provisioning_failure(failure_fn(ip))
               if isinstance(marker_text, str) and not ready else None)
    result = classify(domstate=domstate, ready=ready, elapsed_s=elapsed,
                      failed=failure is not None)
    pending = state.get("answer_iso_pending")
    outdated_from = (outdated_version(marker_text, expected, dumpxml_fn)
                     if result != READY and failure is None and not pending
                     else None)
    if outdated_from is not None:
        result = OUTDATED
    # Read BEFORE the redefinition, which removes the ISO from the domain:
    # the definition is the only place its path is written. Paths a previous
    # pass could not delete are carried in the state, since by then the
    # domain may no longer name them.
    iso_paths = [p for p in pending if isinstance(p, str)] if isinstance(
        pending, list) else []
    if result == READY:
        iso_paths += [p for p in answer_iso_paths(dumpxml_fn())
                      if p not in iso_paths]
    new_state = {"first_running_at": first_running_at,
                 "classification": result, "last_probe_at": now}
    if iso_paths:
        new_state["answer_iso_pending"] = iso_paths
    save_state(state_path, new_state)

    if result == READY:
        print(f"guest-ready: temoin de provisionnement a jour (version "
             f"{expected}) sur {ip} apres {int(elapsed)}s - "
             "provisionnement termine")
        # The timer stops ONLY once the redefinition itself has actually
        # succeeded - not merely because the marker was found. A ready
        # guest that still carries its install media is not yet the
        # terminal state this script exists to reach: stopping here
        # unconditionally would mean the domain keeps its install media
        # FOREVER, since nothing would ever retry the redefinition again.
        if redefine_fn():
            print("guest-ready: domaine redefini sans les medias "
                 "d installation")
            # Only now: until the definition stopped naming it, a start of
            # the domain would still look for the ISO.
            remaining = remove_answer_iso(iso_paths, unlink_fn)
            new_state.pop("answer_iso_pending", None)
            if remaining:
                new_state["answer_iso_pending"] = remaining
            save_state(state_path, new_state)
            if not remaining:
                stop_fn()
        else:
            print("guest-ready: la redefinition sans les medias a echoue - "
                 "le domaine garde les medias d installation ; nouvelle "
                 "tentative au prochain passage de ce minuteur",
                 file=sys.stderr)
    elif result == OUTDATED:
        print(f"guest-ready: the guest finished provisioning with payload "
              f"version {outdated_from}, this package ships {expected}, and the "
              f"domain carries no install media: no installation is in "
              f"progress, so there is nothing to wait for. The guest lags "
              f"behind its package until it is rebuilt "
              f"(docs/console-dettes.md, C7). Timer stopped.", file=sys.stderr)
        stop_fn()
    elif result == FAILED:
        # Reported once, on the transition; the watch then goes on at the
        # FAILED_RECHECK_S pace so a late PROVISION.done is still followed
        # by the steady-state redefinition (the READY branch above).
        if previous != FAILED:
            if failure is not None:
                cause = (f"provisioning stage {failure['stage']} failed at "
                         f"{failure['failed']}: {failure['error']} "
                         f"({STATE_DIR_GUEST}\\{FAILURE_NAME})")
            else:
                cause = (f"{_marker_detail(marker_text, expected)}, timeout "
                         f"of {INSTALL_TIMEOUT_S}s exceeded")
            print(f"guest-ready: FAILED - domain running for {int(elapsed)}s, "
                  f"{cause}. Still checking every {FAILED_RECHECK_S}s for a "
                  "late PROVISION.done.", file=sys.stderr)
    else:
        detail = _marker_detail(marker_text, expected)
        print(f"guest-ready: installation en cours depuis {int(elapsed)}s "
             f"({detail})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
