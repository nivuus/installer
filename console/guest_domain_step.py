"""The `define` and `start` steps: what the libvirt domain is, and booting it.

Split out of guest_steps.py. DomainProbe reads the domain through `virsh`;
its observations are also what the `build` step and the wipe guard ask.
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from guest_step import DOMAIN_NAME
from nvme_identity import domain_matches_disk

# The states in which the guest is already up, listed positively rather than
# excluding "shut off". `in shutdown` and `crashed` are states to get OUT of,
# not successes: read as "already started" they would leave a crashed guest
# untouched and the console dark. virsh emits them in English under LC_ALL=C,
# which default_virsh forces.
DOMAIN_UP_STATES = frozenset({"running", "idle", "paused", "pmsuspended"})


# --- the boot-key assist -------------------------------------------------- #
# The LTSC medium shows "Press any key to boot from CD or DVD......" and the
# firmware only waits a few seconds for it. Measured on the real console,
# 2026-08-28: left untouched, the guest sat on that prompt for 42 MINUTES,
# disk usage frozen at 194 KiB (nothing had been written), until the prompt
# expired and UEFI gave up with "BdsDxe: No bootable option or device was
# found" - there being no OTHER bootable device, the blank target disk. A
# single KEY_ENTER sent by hand is what got Setup running and the disk
# growing. This is not a superstition: it is the measured answer to a real
# prompt on this exact medium.
#
# BOUNDED, and the bound is not an elegance, it is the correctness. The
# prompt is live for a few seconds only; docs/superpowers/plans/recette-b.md
# (the accepted recipe this mirrors) records what unbounded ENTERs hit once
# it is gone - Windows Setup, mid-install, is showing screens of its own,
# and a "Are you sure you want to quit?" dialog once froze a build at 8%
# because the extra ENTER activated the focused Cancel button. Past the
# boot window a "helpful" keystroke is not help, it is blind input into a
# live installer.
BOOT_KEY_ATTEMPTS = 12
BOOT_KEY_INTERVAL_S = 1.0


def send_boot_keys(virsh: Callable[..., object],
                   sleep: Callable[[float], None] = time.sleep,
                   domain: str = DOMAIN_NAME) -> None:
    """Nudge past the CD boot prompt: KEY_ENTER, once a second, BOOT_KEY_ATTEMPTS times.

    Never raises: this is an aid for a medium that shows the prompt, not a
    condition the start step depends on - a medium with no such prompt is
    completely unaffected by it (send-key lands on nothing, harmlessly), and
    a `virsh send-key` failure (domain gone, libvirtd unreachable) is logged
    and skipped rather than turned into a failed guest start.
    """
    for attempt in range(1, BOOT_KEY_ATTEMPTS + 1):
        try:
            proc = virsh("send-key", domain, "--codeset", "linux", "KEY_ENTER")
            rc = getattr(proc, "returncode", 1)
            if rc != 0:
                print(f"send-key {attempt}/{BOOT_KEY_ATTEMPTS} to {domain}: "
                     f"virsh exited {rc} (ignored, boot-prompt aid only)",
                     file=sys.stderr)
        except OSError as exc:
            print(f"send-key {attempt}/{BOOT_KEY_ATTEMPTS} to {domain}: "
                 f"{exc} (ignored, boot-prompt aid only)", file=sys.stderr)
        sleep(BOOT_KEY_INTERVAL_S)


@dataclass
class DomainProbe:
    """The domain-side observations of one plan, read live at every call.

    Each method was a closure of guest_steps.plan_steps(); they share the
    plan's `virsh`, the dedicated disk and the two media paths.
    """
    virsh: Callable[..., object]
    disk: str
    hw: Mapping[str, object]
    source_iso: str
    iso_out: Path
    pci_address_of: Callable[[str], str | None] | None = None

    def answer_iso_consumed(self) -> bool:
        """Is the domain the steady-state one - defined, no install medium,
        the right disk? Same reading as domain_defined()'s regime branch."""
        xml = self.defined_xml()
        if xml is None:
            return False        # unreachable libvirtd proves nothing
        if self.source_iso in xml or str(self.iso_out) in xml:
            return False
        return domain_matches_disk(xml, self.disk,
                                   pci_address_of=self.pci_address_of,
                                   hw=self.hw)

    def defined_xml(self) -> str | None:
        """The domain's current definition, or None when it is not defined."""
        proc = self.virsh("dumpxml", DOMAIN_NAME)
        if getattr(proc, "returncode", 1) != 0:
            return None         # unreachable libvirtd is not "already done"
        return proc.stdout or ""

    def domain_defined(self) -> bool:
        """Is the domain ALREADY what it should be - not merely "a domain
        named Windows", and not merely "carries the right ISOs".

        Two things identify the domain, and neither alone is enough:

          * WHICH MEDIA it carries - both, matching this run's own paths, or
            neither. "It exists" was a sufficient predicate only while this
            step emitted one single, unchanging XML shape; it now emits the
            INSTALL domain, so a pre-existing Windows domain without media -
            the nominal case when reinstalling a console, and the case on
            any host that has ever run one - must NOT read as done unless
            hardware also agrees (see the next point), or `start` would boot
            whatever disk that stale domain happened to carry, silently.
          * WHICH PHYSICAL DISK it hands the guest - domain_matches_disk(),
            never the ISO paths for this: they are FIXED paths under the
            workdir, unchanged by which 'dedicated_nvme' answer was given,
            so changing that answer rebuilds the ISO but, without this
            check, leaves an already-defined domain pointing at the OLD
            disk - exactly the gap round-2 review found.

        A domain carrying NEITHER medium, with the RIGHT disk wired up, is
        the STEADY-STATE (regime) domain guest-ready-watch.py's own
        redefine_steady_state() produces once the guest is provisioned - and
        that is a TERMINAL, LEGITIMATE outcome, not work still to do.
        Treating it as "not done" replays this step at every activation
        retry, without --keyed-varstore (that flag is guest-ready-watch.py's
        own escape hatch, never this step's - see domain.py's
        guard_fresh_varstore() docstring for why); domain.py's varstore
        guard then refuses FOREVER, since the varstore the earlier
        media-carrying `define` created already exists - and the guard's own
        documented remedy, `virsh undefine Windows --nvram`, would
        REINSTALL Windows over a console that already works. A domain
        carrying exactly ONE medium, or the right disk but the wrong media
        state otherwise, is never a state to accept - see the branches
        below.
        """
        xml = self.defined_xml()
        if xml is None:
            return False
        has_windows_iso = self.source_iso in xml
        has_unattend_iso = str(self.iso_out) in xml
        identity_ok = domain_matches_disk(xml, self.disk,
                                          pci_address_of=self.pci_address_of,
                                          hw=self.hw)
        if has_windows_iso and has_unattend_iso:
            return identity_ok
        if not has_windows_iso and not has_unattend_iso:
            return identity_ok  # the regime domain: terminal when it agrees
        return False             # exactly one medium: half-defined, never done

    def define_argv(self, define_cmd: list[str]) -> list[str]:
        """The argv to define with, --replace added only when one is there.

        guard_replace() refuses to redefine an existing domain without it, so
        without this the step would fail on exactly the case domain_defined()
        just declared undone. It is never passed blindly: on a fresh host
        there is nothing to replace, and the flag stays off.

        This DOES discard a hibernated session on a host where "Windows" is
        already the owner's production VM. guard_fresh_varstore() is the
        remaining backstop - it refuses while the old varstore is there, and
        clearing it is deliberate operator action.
        """
        if self.defined_xml() is None:
            return define_cmd
        return define_cmd + ["--replace"]

    def carries_install_media(self) -> bool:
        """Is the domain, RIGHT NOW, wired to BOTH installation media?

        This is the "am I about to boot an installer?" question, and it is
        NOT the same question as domain_defined() - which also answers True
        for the steady-state domain carrying NEITHER medium, a terminal and
        legitimate state. Here only the media-carrying shape counts.
        """
        xml = self.defined_xml()
        if xml is None:
            return False        # unreachable libvirtd proves nothing
        return self.source_iso in xml and str(self.iso_out) in xml

    def domain_up(self) -> bool:
        proc = self.virsh("domstate", DOMAIN_NAME)
        if getattr(proc, "returncode", 1) != 0:
            return False        # unreachable libvirtd is not "already done"
        return (proc.stdout or "").strip() in DOMAIN_UP_STATES

    def start(self, runner: Callable[..., None], start_cmd: list[str],
              sleep: Callable[[float], None]) -> None:
        """Start the domain, then help it past the CD boot prompt - IF, and
        only if, this start is a start OF THE INSTALLATION MEDIA.

        TWO conditions, and the second one is the load-bearing one.

        `domain_up()` is read BEFORE `runner(start_cmd)`, never after: the
        question is not "is the guest up now" (true the instant `virsh
        start` returns), it is "was it already up before I touched it". In
        the normal pipeline (activate.py's run_steps) that is already
        guaranteed by already_done() gating whether run() is even called;
        the check is repeated here so this step is safe on its own.

        THAT CHECK ALONE IS NOT ENOUGH, and believing it was is the defect
        this docstring used to carry. A HIBERNATED CONSOLE IS `shut off`.
        The whole energy strategy of this host rests on S4 (`shutdown /h
        /f` from vm-idle-shutdown.sh), and libvirt reports a hibernated
        domain exactly as it reports one that never booted - so `was_up`
        answers False for a console whose owner has a session, and games,
        waiting inside it. `virsh start` RESUMES that session, and twelve
        KEY_ENTER then land in it. The activation unit re-runs at every
        boot until the stamp exists, and a GPU hook refusing the `start`
        step is documented as EXPECTED, so this path is reachable, not
        theoretical.

        The discriminant that does hold is what the domain is wired to:
        carries_install_media() is true only while BOTH installation media
        are attached, which is the shape the `define` step above produces
        and the shape guest-ready-watch.py's redefine_steady_state()
        REMOVES once the guest is provisioned. A hibernated production
        console is the steady-state domain: no media, no keystrokes. A
        fresh install is about to sit on "Press any key to boot from CD or
        DVD......": media, keystrokes. Read before the start, like the
        other one, and for the same reason - it must describe the domain
        this call found, not the one it leaves behind.
        """
        booting_media = self.carries_install_media()
        was_up = self.domain_up()
        runner(start_cmd)
        if not was_up and booting_media:
            send_boot_keys(self.virsh, sleep)
