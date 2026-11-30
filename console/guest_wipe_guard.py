"""The guard that refuses to wipe a disk which already carries a console, unasked.

Split out of guest_steps.py. The `build` step (guest_build_step.py) runs it
both before trusting an already-built ISO and before building one.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Mapping

from guest_step import DOMAIN_NAME, GuestBuildError
from nvme_identity import disk_pci_identity, hostdev_source_addresses

# guest/autounattend.py's DISK_MODES. Copied, not imported: see
# guest_steps.py's module docstring.
#
# "wipe" RECREATES THE WHOLE PARTITION TABLE of the dedicated disk; "rebuild"
# reformats the system partition and nothing else. On the production console
# both C: and D: live on ONE physical disk, so the difference between these
# two words is the difference between keeping and destroying the games
# partition. See refuse_implicit_wipe() for what that costs.
DISK_MODES = ("wipe", "rebuild")


# Where libvirt keeps a domain's PERSISTENT definition, for qemu:///system.
# Measured on the production host 2026-09-05: `virsh uri` answers
# qemu:///system (no LIBVIRT_DEFAULT_URI in the environment, no uri_default in
# /etc/libvirt/libvirt.conf), and /etc/libvirt/qemu/Windows.xml is there,
# 9188 bytes, 0600, carrying its <hostdev> elements. There is no session-scope
# tree on this host (~/.config/libvirt/qemu does not exist).
LIBVIRT_QEMU_CONFIG_DIR = "/etc/libvirt/qemu"


def domain_definition_on_disk(config_dir: str | Path = LIBVIRT_QEMU_CONFIG_DIR,
                              name: str = DOMAIN_NAME) -> bool:
    """Is a persistent definition for `name` present on this host's disk?

    THIS IS WHAT LETS A DEAD DAEMON STOP BEING AN ALIBI. Every other predicate
    of the guest build reads the domain THROUGH libvirtd, so an unreachable
    libvirtd makes them all answer "no" - and for most of them that is right,
    because they ask "is this already done", where an unknown answer is
    correctly not a "yes". refuse_implicit_wipe() asks "is there something to
    lose", and there a dead informant must not read as "nothing to lose".

    A definition does not need the daemon to exist: it is a file. So the
    question "has a console ever been defined on this host" is answerable
    while libvirtd is down, and that is exactly the question the guard needs.

    EXACT NAME, never a prefix match. libvirt leaves siblings next to the real
    file - `Windows.xml.backup-20251018-095837` is on the production host
    right now - and a prefix test would read a backup as a definition. It
    would err on the safe side here, but it would also refuse forever on a
    host where the domain was properly undefined, which is a different bug.
    """
    return (Path(config_dir) / f"{name}.xml").is_file()


def requested_disk_mode(answers: Mapping[str, object]) -> tuple[str, bool]:
    """The disk mode and whether the operator actually asked for it.

    The second element is the whole point. build.py defaults `--disk-mode` to
    "wipe" and plan_steps() used to pass no flag at all, so the destructive
    mode was reached BY OMISSION - nobody ever typed it, and nothing ever
    said so. Distinguishing "wipe because it was asked for" from "wipe
    because nothing was said" is what lets refuse_implicit_wipe() stop only
    the second.
    """
    if "disk_mode" not in answers:
        return "wipe", False
    value = answers["disk_mode"]
    if value not in DISK_MODES:
        raise GuestBuildError(
            f"the answer 'disk_mode' expects one of {DISK_MODES}, got "
            f"{value!r}.")
    return str(value), True


def refuse_implicit_wipe(disk: str, disk_mode: str, disk_mode_explicit: bool, *,
                         defined_xml: Callable[[], str | None],
                         definition_on_disk: Callable[[], bool],
                         pci_address_of: Callable[[str], str | None] | None = None
                         ) -> None:
    r"""Refuse to wipe a disk that already carries a console, unasked.

    WHY THIS EXISTS AT ALL. build.py::enforce_disk_mode_guard is mounted
    the wrong way round: it refuses "rebuild" - the mode that only
    reformats C: - and waves "wipe" through, the mode that recreates the
    WHOLE partition table. Since plan_steps() passed no --disk-mode, the
    destructive mode was the one reached by omission. A guard that only
    ever stops the safe path is worse than no guard: it reads, to the
    next person, as if the dangerous path had been considered.

    WHAT A WIPE COSTS HERE, measured on the production guest 2026-09-05.
    ONE physical disk (Samsung SSD 970 EVO Plus 2 TB, GPT) carries both
    C: (111.9 GB) and D: (1750 GB). A wipe takes D: with it:
    D:\Steam (356.93 GB, of which 355.34 GB of installed games), the
    logged-in Steam session, the retro library's shortcuts.vdf,
    D:\Emulation, and D:\state\apollo\credentials - cacert.pem and
    cakey.pem, the APOLLO PAIRING ROOT. Losing that last one means
    re-pairing every Moonlight client in the living room by hand, on a
    machine with no screen. autounattend.xml.j2 carries the scar of
    2026-08-25, when a rebuild ate this partition once already.

    WHAT COUNTS AS PROOF, AND WHAT CANNOT. D:\state\NIVUUS-DATA.id is
    the marker 20-disk.ps1 uses, but it is unreadable from here: the
    dedicated NVMe is bound to vfio-pci and exposes NO block device to
    the host (see hardware.py::parse_nvme_controllers - "lsblk cannot
    see the passthrough disk"). The host-side equivalent is a libvirt
    domain already defined AND already wired to THIS disk: Windows has
    been installed onto it at least once, so its data partition may hold
    everything above.

    THE FIRST CUT OF THIS GUARD NAMED THAT TRAP AND THEN WALKED INTO IT,
    and it is worth spelling out because it never failed a test. It
    refused only on domain_matches_disk(), which resolves the disk
    through /sys/block - the very lookup the paragraph above says is
    impossible for this disk. Measured on the production host
    2026-09-05: /sys/block lists only the host's own nvme0n1,
    disk_pci_identity('/dev/nvme1n1') is None, `virsh dumpxml Windows`
    shows that disk passed through at 0000:03:00.0, and an activation
    with no --disk-mode was NOT refused. Twenty-four suites were green
    throughout, because every one of them injected a `pci_address_of`
    double that returns the address unconditionally - the double
    satisfied exactly the precondition production cannot satisfy. A
    safety guard that is green in test and inert in production is worse
    than an absent one, and this is the shape it takes.

    SO THE RULE IS guest_steps.py's OWN, APPLIED THE RIGHT WAY UP. "When in
    doubt, refuse" - and here doubt is the NORMAL state, not the
    exception, because the passthrough guarantees the disk is not
    resolvable. Only a disk PROVEN to be a different one lets a wipe
    through: an identity that cannot be established never does. That is
    the single behavioural difference from the first cut, and it is the
    difference between a guard that mords and one that does not.

    AN UNREACHABLE libvirtd IS NO LONGER AN ALIBI EITHER. The first cut
    returned silently whenever defined_xml() answered None, on the
    reasoning that a dead daemon proves nothing - true of the DAEMON,
    false of the QUESTION. A domain's persistent definition is a FILE,
    /etc/libvirt/qemu/<name>.xml, and it is there whether or not anything
    is running to serve it (measured on the production host 2026-09-05,
    see LIBVIRT_QEMU_CONFIG_DIR). So the doubt is settled by a fact, not
    by a policy: a definition on disk with no daemon to read it means a
    console IS there and we have merely lost the ability to look at it -
    refuse. No definition at all means a plausibly fresh machine with
    nothing to lose - pass, with the explicit-mode requirement unchanged.
    That is what keeps this from blocking a first install on a host where
    libvirt is not up yet, without letting a dead informant wave a wipe
    through.

    WHAT THIS STILL CANNOT DO, and it is named here rather than hidden -
    the previous version's comment described the vfio trap and then walked
    into it, so the limits of this one are worth stating exactly:

      * It reads the SYSTEM scope only. A domain defined under
        qemu:///session (~/.config/libvirt/qemu) is invisible to
        domain_definition_on_disk(), so on a host driven that way a dead
        daemon would once again let an implicit wipe through. This host is
        qemu:///system and has no session tree at all; a host that is not
        must pass its own `definition_on_disk`.
      * It proves EXISTENCE, never IDENTITY. With the daemon down there is
        no XML, so nothing says which disk that definition passes through
        - the refusal is deliberately coarser in this branch, and it can
        refuse a wipe of a disk that the defined console never used.
        Refusing too much here costs an operator one explicit answer;
        refusing too little costs the games partition.
      * It cannot see a console that was installed and then UNDEFINED. The
        disk would still be full and the file gone. Nothing host-side
        survives that, and no guard in this module can.
    """
    if disk_mode_explicit or disk_mode != "wipe":
        return
    xml = defined_xml()
    if xml is None:
        if not definition_on_disk():
            return          # no daemon AND no definition: nothing to lose
        raise GuestBuildError(
            f"libvirt cannot be reached, but a persistent domain "
            f"definition for '{DOMAIN_NAME}' is present on this host "
            f"({LIBVIRT_QEMU_CONFIG_DIR}/{DOMAIN_NAME}.xml). A console "
            "has been defined here; only the ability to read it has been "
            "lost, and with libvirtd down there is no XML to say which "
            "disk it uses - so this cannot even check whether "
            f"{disk} is that disk. No --disk-mode was given, and the "
            "default is 'wipe', which RECREATES THE WHOLE PARTITION "
            "TABLE and would destroy the games partition D: along with "
            "C:. Start libvirtd so this can be checked properly, or, if "
            "you have confirmed which disk this is, say the mode in as "
            "many words: '--disk-mode rebuild --target-disk-verified' to "
            "keep the games partition, '--disk-mode wipe' to erase the "
            "whole disk.")
    # NOT domain_matches_disk(): it folds "different disk" and "cannot
    # tell" into one False, and those are OPPOSITE answers to the
    # question asked here. See its docstring, and disk_pci_identity's.
    identity = disk_pci_identity(disk, pci_address_of=pci_address_of)
    if identity is not None and identity not in hostdev_source_addresses(xml):
        return                  # proven to be some other disk
    if identity is None:
        constat = (
            f"a libvirt domain '{DOMAIN_NAME}' is already defined on "
            f"this host, and {disk}'s identity CANNOT BE ESTABLISHED "
            "from here - the console's own disk is bound to vfio-pci, "
            "so it has no block device the host can read, and 'this is "
            "a different disk' can therefore never be proven, only "
            "assumed")
    else:
        constat = (
            f"{disk} already carries a console: the libvirt domain "
            f"'{DOMAIN_NAME}' is defined against this exact disk")
    raise GuestBuildError(
        f"{constat}. No --disk-mode was given, and the default is "
        "'wipe', which RECREATES THE WHOLE PARTITION TABLE - it would "
        "destroy the games partition D: as well as C:, and on this "
        "machine both live on that one disk: the Steam library and its "
        "logged-in session, the retro library's shortcuts.vdf, "
        "D:\\Emulation, and D:\\state\\apollo\\credentials - the Apollo "
        "pairing root, whose loss means re-pairing every Moonlight "
        "client by hand. To reinstall Windows and KEEP the games "
        "partition, answer '--disk-mode rebuild --target-disk-verified' "
        "once you have confirmed this is the right disk. To genuinely "
        "erase the whole disk, ask for it in as many words with "
        "'--disk-mode wipe'.")
