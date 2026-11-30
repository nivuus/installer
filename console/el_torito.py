"""Where an ISO image keeps its UEFI El Torito boot image.

Read by boot_medium.py, which replaces that one image (and nothing else) in
a copy-on-write overlay of the Windows medium. Read by hand, like
iso_volume.py and for the same reason: a few fields of a few sectors.

Specification: "El Torito" Bootable CD-ROM Format Specification 1.0
(Phoenix/IBM, 1995), sections 2.0-2.5, plus the EFI platform ID 0xEF that
the UEFI specification (section 13.3.2.1, "ISO-9660 and El Torito") adds.
"""
from __future__ import annotations

from pathlib import Path

ISO_SECTOR = 2048
# The Boot Record Volume Descriptor is the first descriptor of the set when
# the image is bootable: sector 17, right after the primary at sector 16.
# Measured on the LTSC medium too (xorriso -report_el_torito: catalog at 22).
BOOT_RECORD_SECTOR = 17
BOOT_SYSTEM_ID = b"EL TORITO SPECIFICATION"
CATALOG_POINTER_OFFSET = 0x47
ENTRY_SIZE = 32
# Section header IDs: 0x90 = more headers follow, 0x91 = final header.
SECTION_HEADER_IDS = (0x90, 0x91)
BOOTABLE = 0x88
PLATFORM_EFI = 0xEF
# A catalog is one sector in practice; bound the walk to it so a damaged
# catalog cannot send the reader through the whole image.
MAX_CATALOG_ENTRIES = ISO_SECTOR // ENTRY_SIZE


class ElToritoError(RuntimeError):
    """The image carries no UEFI El Torito boot image this reader trusts."""


def _boot_catalog(handle) -> bytes:
    handle.seek(BOOT_RECORD_SECTOR * ISO_SECTOR)
    record = handle.read(ISO_SECTOR)
    if (len(record) < ISO_SECTOR or record[0] != 0
            or record[1:6] != b"CD001"
            or record[7:7 + len(BOOT_SYSTEM_ID)] != BOOT_SYSTEM_ID):
        raise ElToritoError("no El Torito boot record at sector 17")
    lba = int.from_bytes(record[CATALOG_POINTER_OFFSET:
                                CATALOG_POINTER_OFFSET + 4], "little")
    handle.seek(lba * ISO_SECTOR)
    catalog = handle.read(ISO_SECTOR)
    if len(catalog) < ISO_SECTOR:
        raise ElToritoError(f"boot catalog at sector {lba} is past the end")
    return catalog


def _validation_ok(entry: bytes) -> bool:
    """The validation entry: header ID 1, key bytes 55 AA, and a checksum
    making the sixteen little-endian words of the entry sum to zero."""
    if entry[0] != 1 or entry[30:32] != b"\x55\xaa":
        return False
    total = sum(int.from_bytes(entry[i:i + 2], "little")
                for i in range(0, ENTRY_SIZE, 2))
    return total & 0xFFFF == 0


def uefi_boot_image_lba(path: str | Path) -> int:
    """The sector at which the image's bootable UEFI El Torito entry starts.

    The entry's own sector count is NOT returned: Microsoft media record 1
    (one 512-byte virtual sector) for a 1.44 MB image, so the count says
    nothing about the image's length. boot_medium.py measures the length
    against the image it expects instead.
    """
    try:
        with open(path, "rb") as handle:
            catalog = _boot_catalog(handle)
    except OSError as exc:
        raise ElToritoError(f"cannot read {path}: {exc.strerror}") from None
    if not _validation_ok(catalog[:ENTRY_SIZE]):
        raise ElToritoError("the boot catalog's validation entry is invalid")
    found: list[int] = []
    index = 2      # validation entry, then the initial (default) entry
    while index < MAX_CATALOG_ENTRIES:
        header = catalog[index * ENTRY_SIZE:(index + 1) * ENTRY_SIZE]
        if header[0] not in SECTION_HEADER_IDS:
            break
        platform = header[1]
        count = int.from_bytes(header[2:4], "little")
        for offset in range(1, count + 1):
            if index + offset >= MAX_CATALOG_ENTRIES:
                raise ElToritoError("a boot catalog section overruns its sector")
            entry = catalog[(index + offset) * ENTRY_SIZE:
                            (index + offset + 1) * ENTRY_SIZE]
            if platform == PLATFORM_EFI and entry[0] == BOOTABLE:
                found.append(int.from_bytes(entry[8:12], "little"))
        if header[0] == 0x91:
            break
        index += count + 1
    if len(found) != 1:
        raise ElToritoError(
            f"expected exactly one bootable UEFI El Torito entry, found "
            f"{len(found)}")
    return found[0]
