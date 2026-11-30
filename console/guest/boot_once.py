"""Boot the install medium exactly once: a UEFI BootNext seeded in the varstore.

Why a one-shot is needed at all. The install domain carries the no-prompt
boot medium (console/boot_medium.py), so the medium itself no longer asks
for a key - and no longer protects anything either: whatever boots it enters
Windows Setup. The prompt existed to make Setup's own reboots fall through
to the disk; without it the disk must come first in the boot order, which
on a REBUILD (the dedicated NVMe still holds the previous, bootable Windows)
would boot the old system instead of Setup.

UEFI defines the one-shot (UEFI 2.10, section 3.1.2): firmware boots the
option named by BootNext once, and deletes BootNext before booting it, so
every later boot - Setup's reboots included - follows BootOrder. The domain
template therefore gives the NVMe boot order 1 and the medium boot order 2,
and this module writes Boot0099 (the medium) + BootNext=0x0099 into the
FRESH varstore, before the first start.

Why order 2 and not none: OVMF rebuilds BootOrder from QEMU's fw_cfg
"bootorder" at every boot and DELETES the Boot#### of every unmatched
PCI-rooted option (OvmfPkg/Library/QemuBootOrderLib, BootOrderComplete() and
PruneBootVariables()), and it does so before BdsDxe reads BootNext. A
medium without a boot order would see Boot0099 deleted, and BootNext then
names nothing. Measured on this host's OVMF (2025.02-8+deb13u1, secure-boot
code + MS varstore): with order 2, the seeded Boot0099 boots first, and a
system_reset afterwards boots the NVMe.

The varstore is edited with python3-virt-firmware (Gerd Hoffmann's edk2
varstore tooling, packaged in Debian), never by hand. Every varstore this
package writes also carries Microsoft's current Secure Boot keys
(secureboot_keys.py): the Debian template alone holds only the 2011 ones,
and a REBUILD keeps an ESP whose boot manager may be signed by the 2023 CA.
"""
from __future__ import annotations

import os
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

from secureboot_keys import SecureBootKeysError, enroll_current_keys

BOOT_OPTION = 0x0099
BOOT_TITLE = "Windows install medium"

# UEFI 2.10, section 10.3: device path node encodings.
_ACPI_PCI_ROOT = struct.pack("<BBHII", 2, 1, 12, 0x0A0341D0, 0)  # PciRoot(0x0)
_END = bytes([0x7F, 0xFF, 4, 0])


class BootOnceError(RuntimeError):
    """The domain or the varstore is not one this module can arm."""


def _int(value: str | None, what: str) -> int:
    try:
        return int(value or "", 0)
    except ValueError:
        raise BootOnceError(f"unreadable {what} {value!r} in the domain XML") from None


def medium_device_path(domain_xml: str, medium: str) -> bytes:
    """PciRoot(0x0)/Pci(slot,function)/Sata(unit,0xFFFF,0) for `medium`.

    Read from the DEFINED domain (`virsh dumpxml --inactive`), where libvirt
    has written every address it assigned: the disk's drive address names
    its SATA controller and unit, the controller's PCI address its slot. Only
    a controller on the root bus is accepted - anything behind a bridge
    would need the bridge in the path, and this domain never places one
    there.
    """
    try:
        root = ET.fromstring(domain_xml)
    except ET.ParseError as exc:
        raise BootOnceError(f"the domain XML does not parse: {exc}") from None
    disk = next((d for d in root.iter("disk")
                 if (d.find("source") is not None
                     and d.find("source").get("file") == medium)), None)
    if disk is None:
        raise BootOnceError(f"the domain carries no disk backed by {medium}")
    target = disk.find("target")
    drive = disk.find("address")
    if (target is None or target.get("bus") != "sata" or drive is None
            or drive.get("type") != "drive"):
        raise BootOnceError(f"{medium} is not on a SATA drive address")
    controller_index = drive.get("controller", "0")
    unit = _int(drive.get("unit"), "SATA unit")
    if _int(drive.get("bus", "0"), "SATA bus") != 0:
        raise BootOnceError(f"{medium} sits behind a SATA port multiplier")
    controller = next((c for c in root.iter("controller")
                       if c.get("type") == "sata"
                       and c.get("index") == controller_index), None)
    pci = controller.find("address") if controller is not None else None
    if pci is None or pci.get("type") != "pci":
        raise BootOnceError(
            f"SATA controller {controller_index} has no PCI address")
    if _int(pci.get("domain"), "PCI domain") or _int(pci.get("bus"), "PCI bus"):
        raise BootOnceError(
            f"SATA controller {controller_index} is not on the root bus")
    slot = _int(pci.get("slot"), "PCI slot")
    function = _int(pci.get("function"), "PCI function")
    return (_ACPI_PCI_ROOT
            + struct.pack("<BBHBB", 1, 1, 6, function, slot)
            + struct.pack("<BBHHHH", 3, 0x12, 10, unit, 0xFFFF, 0)
            + _END)


def seed_varstore(template: str, dest: str,
                  device_path: bytes | None = None) -> None:
    """Write `dest`: `template` with Microsoft's current Secure Boot keys
    enrolled, plus - when `device_path` is given - Boot0099 -> device_path
    and BootNext.

    Atomic (temp file, then rename) and 0600 like the varstore libvirt would
    have created: an interrupted seed leaves no varstore at all, so the
    `define` step reads as undone and re-runs, rather than a half-written
    file that libvirt would boot.
    """
    try:
        from virt.firmware.efi import devpath  # noqa: PLC0415
        from virt.firmware.varstore import edk2  # noqa: PLC0415
    except ImportError:
        raise BootOnceError(
            "python3-virt-firmware is not installed; it is what writes the "
            "one-shot boot entry into the varstore") from None
    try:
        if not edk2.Edk2VarStore.probe(template):
            raise BootOnceError(f"{template} is not a raw edk2 varstore")
        store = edk2.Edk2VarStore(template)
    except OSError as exc:
        raise BootOnceError(
            f"cannot read the varstore template {template}: "
            f"{exc.strerror or exc}") from None
    varlist = store.get_varlist()
    try:
        enroll_current_keys(varlist)
    except SecureBootKeysError as exc:
        raise BootOnceError(f"cannot key the varstore: {exc}") from None
    if device_path is not None:
        varlist.set_boot_entry(BOOT_OPTION, BOOT_TITLE,
                               devpath.DevicePath(device_path))
        varlist.set_boot_next(BOOT_OPTION)
    partial = Path(dest).with_name(Path(dest).name + ".partial")
    try:
        store.write_varstore(str(partial), varlist)
        os.chmod(partial, 0o600)
        os.replace(partial, dest)
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise BootOnceError(
            f"cannot write the varstore {dest}: {exc.strerror or exc}") from None
