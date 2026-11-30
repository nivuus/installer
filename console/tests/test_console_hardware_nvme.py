#!/usr/bin/env python3
"""Tests for the passthrough NVMe helpers of console/hardware.py: which
controller is handed to the guest, and the block-device side of it (whole
disk of a partition, /dev/... <-> PCI address, real size).

The NVMe selection runs on captured `lspci` text; every sysfs lookup runs
against a fake tree built in a temp dir (or NIVUUS_SYSFS_BLOCK pointing at
one). So these tests run anywhere and do not depend on the machine they
execute on.

Run: python3 console/tests/test_console_hardware_nvme.py
"""
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from hardware_fixture import LSPCI, check, check_raises, failures  # noqa: E402

import hardware  # noqa: E402

# Test the whole-disk name extractor against a fake sysfs tree (same approach
# as scripts/tests/test_pcie_wifi_link_guard.sh), so this does not depend on
# what block devices happen to exist on the machine running the test.
with tempfile.TemporaryDirectory() as fake_root:
    def _make_partition(disk, part):
        disk_dir = os.path.join(fake_root, disk)
        part_dir = os.path.join(disk_dir, part)
        os.makedirs(part_dir, exist_ok=True)
        with open(os.path.join(part_dir, "partition"), "w") as fh:
            fh.write("3\n")
        os.symlink(os.path.join(disk, part), os.path.join(fake_root, part))

    def _make_whole_disk(disk):
        os.makedirs(os.path.join(fake_root, disk), exist_ok=True)

    _make_partition("nvme0n1", "nvme0n1p3")
    _make_whole_disk("sda")
    _make_partition("mmcblk0", "mmcblk0p1")

    check(
        "partition name resolves to parent disk",
        hardware._whole_disk_name("nvme0n1p3", sysfs_root=fake_root),
        "nvme0n1",
    )
    check(
        "whole-disk name unchanged",
        hardware._whole_disk_name("sda", sysfs_root=fake_root),
        "sda",
    )
    check(
        "mmcblk-style partition resolves to parent disk",
        hardware._whole_disk_name("mmcblk0p1", sysfs_root=fake_root),
        "mmcblk0",
    )
    check(
        "missing node falls back to the name unchanged",
        hardware._whole_disk_name("nonexistent0", sysfs_root=fake_root),
        "nonexistent0",
    )

ctrls = hardware.parse_nvme_controllers(LSPCI)
check("two NVMe controllers", len(ctrls), 2)
check("host controller listed", ctrls[0]["address"], "0000:02:00.0")
check("guest controller listed", ctrls[1]["address"], "0000:03:00.0")

picked = hardware.select_passthrough_nvme(ctrls, {"0000:02:00.0"})
check("picks the controller that is not the host root", picked["address"], "0000:03:00.0")
check("picked id", picked["id"], "144d:a808")

# Refusing to guess is the whole point: this disk gets wiped.
check_raises(
    "host unknown is never a guess",
    hardware.HardwareError,
    lambda: hardware.select_passthrough_nvme(ctrls[:1], set()),
)
check_raises(
    "no candidate left",
    hardware.HardwareError,
    lambda: hardware.select_passthrough_nvme(
        ctrls, {"0000:02:00.0", "0000:03:00.0"}
    ),
)
check_raises(
    "no controller at all",
    hardware.HardwareError,
    lambda: hardware.select_passthrough_nvme([], {"0000:02:00.0"}),
)

# --- le cas ISO LIVE : la racine hote n est PAS identifiable -------------- #
# C est le chemin PRINCIPAL du package, et l ancien selecteur y refusait sur
# TOUTES les machines : sur un support live la racine est l image live, aucun
# disque PCI ne la porte, donc host_root_pci_addresses() rend None et un
# selecteur qui en derive n a jamais de quoi decider. La reponse de
# l operateur (dedicated_nvme) est la seule information presente des deux
# cotes : elle CHOISIT, et l exclusion de la racine hote devient une
# assertion qui, faute de racine identifiable, ne s applique simplement pas.
picked_live = hardware.select_passthrough_nvme(
    ctrls, None, wanted_address="0000:03:00.0")
check("ISO live : la reponse de l operateur choisit malgre une racine "
      "inconnue", picked_live["address"], "0000:03:00.0")
check("ISO live : et l id suit", picked_live["id"], "144d:a808")

# Meme chose vue depuis la fonction pure qui decompose l adresse.
resolved_live = hardware.resolve_passthrough_nvme(
    LSPCI, None, wanted_address="0000:03:00.0")
check("ISO live : l adresse est decomposee", resolved_live["bus"], "0x03")

# Sans reponse ET sans racine identifiable, il ne reste rien pour decider :
# le refus d origine tient, c est le seul cas ou il etait justifie.
check_raises(
    "ISO live sans reponse : plus rien pour decider, refus",
    hardware.HardwareError,
    lambda: hardware.select_passthrough_nvme(ctrls, None),
)

# Une reponse qui ne correspond a AUCUN controleur NVMe doit etre refusee, et
# le refus doit nommer ce qui est attendu - sinon l operateur ne peut pas
# corriger sa reponse.
try:
    hardware.select_passthrough_nvme(ctrls, None,
                                     wanted_address="0000:00:02.0")
    failures.append("une adresse qui n est pas un NVMe aurait du lever")
except hardware.HardwareError as exc:
    check("le refus nomme l adresse demandee", "0000:00:02.0" in str(exc), True)
    check("le refus nomme les controleurs connus",
          "0000:03:00.0" in str(exc), True)

# L assertion de securite reste vraie quand la racine EST identifiable : une
# reponse qui designe le disque de l hote est refusee, elle ne devient pas
# une autorisation parce que l operateur l a ecrite.
try:
    hardware.select_passthrough_nvme(ctrls, {"0000:02:00.0"},
                                     wanted_address="0000:02:00.0")
    failures.append("le disque de la racine hote aurait du etre refuse")
except hardware.HardwareError as exc:
    check("le refus dit que le disque porte la racine hote",
          "host root" in str(exc), True)

# The template consumes nvme.bus / nvme.slot / nvme.function, so the resolved
# record must be decomposed, not just {address, id}.
resolved = hardware.resolve_passthrough_nvme(LSPCI, {"0000:02:00.0"})
check("resolved address", resolved["address"], "0000:03:00.0")
check("resolved bus", resolved["bus"], "0x03")
check("resolved slot", resolved["slot"], "0x00")
check("resolved function", resolved["function"], "0x0")
check("resolved id", resolved["id"], "144d:a808")

# --- pci_address_for_device : le pont entre /dev/... et une adresse PCI --- #
check("un chemin introuvable rend None",
      hardware.pci_address_for_device("/dev/nexistepas0n1"), None)

# Sur un arbre sysfs factice, pour que la traduction /dev/... -> adresse PCI
# soit verifiee sans dependre des disques de la machine qui execute le test.
with tempfile.TemporaryDirectory() as fake_block:
    os.makedirs(os.path.join(fake_block, "nvme9n1", "device"))
    os.makedirs(os.path.join(fake_block, "pci", "0000:03:00.0"))
    os.symlink(os.path.join(fake_block, "pci", "0000:03:00.0"),
               os.path.join(fake_block, "nvme9n1", "device", "device"))
    check("un disque connu se traduit en adresse PCI",
          hardware.pci_address_for_device("/dev/nvme9n1",
                                          sysfs_root=fake_block),
          "0000:03:00.0")
    check("un disque absent de l arbre rend None",
          hardware.pci_address_for_device("/dev/nvme8n1",
                                          sysfs_root=fake_block),
          None)

    # --- block_device_for_pci_address : le sens inverse ------------------ #
    # resolve.py en a besoin quand le NVMe a passer est choisi AUTOMATIQUEMENT
    # (pas de reponse dedicated_nvme) : il n a alors qu une adresse PCI, et
    # doit retrouver le /dev/... pour lire sa taille avant que vfio-pci ne
    # fasse disparaitre le peripherique bloc.
    check("une adresse connue rend son peripherique bloc",
          hardware.block_device_for_pci_address("0000:03:00.0",
                                                sysfs_root=fake_block),
          "nvme9n1")
    check("une adresse absente de l arbre rend None",
          hardware.block_device_for_pci_address("0000:09:09.9",
                                                sysfs_root=fake_block),
          None)

# Sans sysfs_root explicite, block_device_for_pci_address() doit honorer
# NIVUUS_SYSFS_BLOCK comme _device_to_pci_address() - c est le meme seam,
# et resolve.py l appelle sans jamais passer sysfs_root lui-meme.
with tempfile.TemporaryDirectory() as fake_block:
    os.makedirs(os.path.join(fake_block, "nvme9n1", "device"))
    os.makedirs(os.path.join(fake_block, "pci", "0000:03:00.0"))
    os.symlink(os.path.join(fake_block, "pci", "0000:03:00.0"),
               os.path.join(fake_block, "nvme9n1", "device", "device"))
    saved = os.environ.get("NIVUUS_SYSFS_BLOCK")
    os.environ["NIVUUS_SYSFS_BLOCK"] = fake_block
    try:
        check("NIVUUS_SYSFS_BLOCK est honore sans sysfs_root explicite",
              hardware.block_device_for_pci_address("0000:03:00.0"),
              "nvme9n1")
    finally:
        if saved is None:
            os.environ.pop("NIVUUS_SYSFS_BLOCK", None)
        else:
            os.environ["NIVUUS_SYSFS_BLOCK"] = saved

# --- block_device_size_bytes : la taille reelle, pas une supposition ----- #
# /sys/block/<name>/size is ALWAYS in 512-byte sectors, whatever the disk's
# physical sector size. A 4 KiB-formatted NVMe still reports here in units of
# 512; multiplying by the physical size would claim eight times the truth.
#
# TWO disks live in this fake tree on purpose: a tree with only one disk
# cannot exercise the membership check at all (a "just take the first disk
# found" mutant is indistinguishable from the real containment check when
# there is only one disk to find). "nvme0n1" sorts alphabetically BEFORE
# "nvme1n1", so for the nvme1n1 partition check below, the wrong disk is
# the one os.listdir would likely see named first - a test that only passed
# because the right disk happened to enumerate first would not prove
# anything. Sizes are picked far apart so a mix-up shows up unmistakably in
# the failure message rather than as a subtle off-by-one.
with tempfile.TemporaryDirectory() as tmp:
    fake = pathlib.Path(tmp) / "nvme1n1"
    fake.mkdir()
    (fake / "size").write_text("1953525168\n")      # 931.5 GiB in 512B sectors
    got = hardware.block_device_size_bytes("/dev/nvme1n1", sysfs_root=tmp)
    check("la taille vient des secteurs de 512 octets", got, 1953525168 * 512)

    other = pathlib.Path(tmp) / "nvme0n1"
    other.mkdir()
    (other / "size").write_text("234441648\n")      # 111.8 GiB - clearly different

    # A partition, not the whole disk: the passthrough hands over the entire
    # PCI device, so sizing must resolve to the parent - and to the RIGHT
    # parent, not merely to a disk that happens to exist in the tree.
    part = fake / "nvme1n1p1"
    part.mkdir()
    (part / "size").write_text("2048\n")
    check("une partition remonte au disque entier",
          hardware.block_device_size_bytes("/dev/nvme1n1p1", sysfs_root=tmp),
          1953525168 * 512)

    # Same check, mirrored onto the other disk, so neither disk can be the
    # one silently hardcoded as "the" answer regardless of which partition
    # was actually asked for.
    other_part = other / "nvme0n1p1"
    other_part.mkdir()
    (other_part / "size").write_text("4096\n")
    check("une partition du second disque ne remonte pas au premier",
          hardware.block_device_size_bytes("/dev/nvme0n1p1", sysfs_root=tmp),
          234441648 * 512)

check_raises("un peripherique inconnu est refuse", hardware.HardwareError,
             lambda: hardware.block_device_size_bytes("/dev/nexistepas",
                                                      sysfs_root="/nowhere"))

# Sans sysfs_root explicite, block_device_size_bytes() doit honorer
# NIVUUS_SYSFS_BLOCK - le meme seam que _device_to_pci_address(). Avant la
# tache 1, sysfs_root valait le litteral "/sys/block" et ignorait la
# variable d environnement : resolve.py, qui n en passe jamais, lisait alors
# le VRAI /sys/block de la machine qui execute les tests au lieu du faux
# arbre - c est exactement ce qui a fait echouer les premiers tests de
# resolve ajoutes dans cette tache (voir le rapport).
with tempfile.TemporaryDirectory() as tmp:
    fake = pathlib.Path(tmp) / "nvme9n1"
    fake.mkdir()
    (fake / "size").write_text("2048\n")
    saved = os.environ.get("NIVUUS_SYSFS_BLOCK")
    os.environ["NIVUUS_SYSFS_BLOCK"] = tmp
    try:
        check("NIVUUS_SYSFS_BLOCK est honore sans sysfs_root explicite",
              hardware.block_device_size_bytes("/dev/nvme9n1"), 2048 * 512)
    finally:
        if saved is None:
            os.environ.pop("NIVUUS_SYSFS_BLOCK", None)
        else:
            os.environ["NIVUUS_SYSFS_BLOCK"] = saved

# --- la selection du NVMe, de facon DETERMINISTE ------------------------- #
# Sur du texte lspci capture, pas sur le materiel de cette machine : c est
# ce qui rend ce test vrai partout. LSPCI vient de hardware_fixture.py
# (repris de test_windows_guest_hardware.py).
try:
    hardware.select_passthrough_nvme(hardware.parse_nvme_controllers(LSPCI),
                                     {"0000:02:00.0"})
    picked = True
except hardware.HardwareError:
    picked = False
check("un NVMe non possede par l hote est selectionnable", picked, True)

try:
    # Les deux controleurs appartiennent a l hote : plus aucun candidat.
    hardware.select_passthrough_nvme(hardware.parse_nvme_controllers(LSPCI),
                                     {"0000:02:00.0", "0000:03:00.0"})
    failures.append("aucun candidat libre aurait du lever HardwareError")
except hardware.HardwareError as exc:
    check("le refus nomme la raison", bool(str(exc).strip()), True)

try:
    hardware.select_passthrough_nvme([], set())
    failures.append("aucun controleur NVMe aurait du lever HardwareError")
except hardware.HardwareError:
    pass

if failures:
    print(f"FAIL ({len(failures)})")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK - NVMe and block-device checks passed")
