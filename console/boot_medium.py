"""The install domain's boot medium: the Windows medium, minus its keypress.

The official LTSC medium's UEFI El Torito image (efisys.bin) runs cdboot.efi,
which prints "Press any key to boot from CD or DVD......" and boots Setup
ONLY if a key arrives within a few seconds. The same medium carries the
no-prompt twin Microsoft ships for exactly this purpose,
efi/microsoft/boot/efisys_noprompt.bin (cdboot_noprompt.efi inside), as
oscdimg's documented `-bootdata:...#pEF,e,befisys_noprompt.bin` option uses
it. This module builds a qcow2 overlay of the medium copy in which the El
Torito UEFI image - and nothing else - is the no-prompt one.

Why an overlay, and not a remastered ISO: the medium is UDF-only (its
ISO 9660 tree holds README.TXT alone, measured with `xorriso -indev`) and
install.wim exceeds 4 GiB, which only UDF carries for Windows Setup;
xorriso writes no UDF (see guest/unattend_iso.py). The overlay keeps every
byte of the medium except the 1.44 MB the El Torito entry points at, and
weighs about 2 MB on disk.

Why not patch the copy in place: a domain defined by an earlier package
version boots that copy with a boot order of its own; a no-prompt medium
there would re-enter Setup at every reboot. The overlay is a separate file
only the domains this version defines ever name.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Callable

from el_torito import ISO_SECTOR, uefi_boot_image_lba
from guest_step import GuestBuildError
from windows_medium import media_identity

BOOT_MEDIUM_FILENAME = "windows-boot.qcow2"
PROMPT_IMAGE = "efi/microsoft/boot/efisys.bin"
NOPROMPT_IMAGE = "efi/microsoft/boot/efisys_noprompt.bin"


def boot_medium_path(workdir: str | Path) -> Path:
    return Path(workdir) / BOOT_MEDIUM_FILENAME


def stamp_path(overlay: Path) -> Path:
    return overlay.with_name(overlay.name + ".source")


def extract_with_7z(iso: str, member: str) -> bytes:
    """One file out of the medium's UDF tree. 7-Zip reads UDF; nothing in
    the Debian base or in xorriso does."""
    try:
        proc = subprocess.run(["7z", "e", "-so", iso, member],
                              capture_output=True, check=False)
    except OSError as exc:
        raise GuestBuildError(
            f"cannot run 7z to read {member} from {iso}: {exc.strerror or exc}"
            " (package 7zip)") from None
    if proc.returncode != 0 or not proc.stdout:
        raise GuestBuildError(
            f"cannot extract {member} from {iso} with 7z "
            f"(exit {proc.returncode}): "
            f"{proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout


def _stamp(source_iso: str, noprompt: bytes) -> str:
    return (f"{media_identity(source_iso)}\n"
            f"noprompt-sha256={hashlib.sha256(noprompt).hexdigest()}\n")


def boot_medium_current(source_iso: str, overlay: Path,
                        extract: Callable[[str, str], bytes] = extract_with_7z
                        ) -> bool:
    """Is the overlay present AND built from this very medium copy?"""
    try:
        recorded = stamp_path(overlay).read_text()
    except OSError:
        return False
    if not overlay.is_file():
        return False
    try:
        return recorded == _stamp(source_iso, extract(source_iso,
                                                      NOPROMPT_IMAGE))
    except GuestBuildError:
        return False


def build_boot_medium(source_iso: str, overlay: Path, *,
                      runner: Callable[..., None],
                      extract: Callable[[str, str], bytes] = extract_with_7z
                      ) -> None:
    """Write the overlay, refusing on any medium whose layout is not the
    one this was measured on.

    The region the El Torito UEFI entry points at must hold EXACTLY the
    prompting efisys.bin, and the no-prompt image must be the same size:
    then replacing that region swaps one FAT image for its twin and
    touches nothing else. Any other layout is refused by name rather than
    patched on a guess.
    """
    prompt = extract(source_iso, PROMPT_IMAGE)
    noprompt = extract(source_iso, NOPROMPT_IMAGE)
    if len(prompt) != len(noprompt):
        raise GuestBuildError(
            f"{PROMPT_IMAGE} ({len(prompt)} B) and {NOPROMPT_IMAGE} "
            f"({len(noprompt)} B) differ in size; this medium's boot image "
            "cannot be swapped in place.")
    offset = uefi_boot_image_lba(source_iso) * ISO_SECTOR
    with open(source_iso, "rb") as handle:
        handle.seek(offset)
        region = handle.read(len(prompt))
    if region != prompt:
        raise GuestBuildError(
            f"the UEFI El Torito image of {source_iso} (sector "
            f"{offset // ISO_SECTOR}) is not {PROMPT_IMAGE}; refusing to "
            "patch a boot layout this package was not measured on.")

    overlay.parent.mkdir(parents=True, exist_ok=True)
    partial = overlay.with_name(overlay.name + ".partial")
    image = overlay.with_name(overlay.name + ".noprompt.bin")
    partial.unlink(missing_ok=True)
    image.write_bytes(noprompt)
    try:
        runner(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "raw",
                "-b", str(Path(source_iso).resolve()), str(partial)])
        runner(["qemu-io", "-f", "qcow2", "-c",
                f"write -q -s {image} {offset} {len(noprompt)}",
                str(partial)])
    finally:
        image.unlink(missing_ok=True)
    os.replace(partial, overlay)
    stamp_path(overlay).write_text(_stamp(source_iso, noprompt))
