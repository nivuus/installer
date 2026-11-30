"""The `define` and `start` steps: what the libvirt domain is, and booting it.

Split out of guest_steps.py. DomainProbe reads the domain through `virsh`;
its observations are also what the `build` step and the wipe guard ask.
"""
from __future__ import annotations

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


# guest/domain.py's NVRAM_PATH. Copied, not imported, like DOMAIN_NAME (see
# guest_steps.py's module docstring); a suite asserts the two agree.
NVRAM_PATH = "/var/lib/libvirt/qemu/nvram/Windows_VARS.fd"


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
    varstore_exists: Callable[[], bool] = lambda: Path(NVRAM_PATH).exists()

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
        """The domain's PERSISTENT definition, or None when it is not defined.

        `--inactive`, never the live XML. Every question asked of this text -
        is the answer ISO consumed, is the domain already defined, is there
        something to wipe, does `define` need --replace - is about what
        `virsh define` stored and the next start will boot. The live XML is
        the RUNNING instance's, and keeps the media it was started with until
        it powers off: guest-ready-watch.py redefines the domain media-less
        while the freshly provisioned guest still runs from its install boot.
        On 2026-11-30 a `nivuus update console` landed in that window; read
        live, the steady console looked like an install domain, so `build`
        wrote the answer ISO (product key, two passwords) back to disk and
        `define` tried to redefine the install shape, stopped only by
        domain.py's varstore guard.
        """
        proc = self.virsh("dumpxml", "--inactive", DOMAIN_NAME)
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
            # The install shape is only done once its varstore exists:
            # domain.py writes it, armed with the one-shot boot to the
            # medium, right after `virsh define`. A define whose seeding
            # failed leaves none, and must run again - started without it,
            # a rebuild would boot the PREVIOUS Windows still on the disk.
            return identity_ok and self.varstore_exists()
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

    def domain_up(self) -> bool:
        proc = self.virsh("domstate", DOMAIN_NAME)
        if getattr(proc, "returncode", 1) != 0:
            return False        # unreachable libvirtd is not "already done"
        return (proc.stdout or "").strip() in DOMAIN_UP_STATES

    def start(self, runner: Callable[..., None], start_cmd: list[str]) -> None:
        """Start the domain, unless it is already up. Nothing else.

        No keystroke is ever sent. The install domain boots its medium once
        through the varstore's BootNext and the medium asks for no key (see
        guest/boot_once.py and boot_medium.py), so there is no prompt to
        answer - and the timed ENTERs this replaced were blind input: on
        2026-11-30 they missed the prompt and opened OVMF's own menus.

        `domain_up()` is read before `runner(start_cmd)`, so this step is safe
        on its own even outside activate.py's run_steps().
        """
        if not self.domain_up():
            runner(start_cmd)
