"""The dedicated disk's size, and the GAMES partition derived from it.

Split out of guest_steps.py, whose plan_steps() refuses a disk too small for
a console before anything else is planned.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Mapping

from guest_step import GuestBuildError

HERE = Path(__file__).resolve().parent

GIB = 1024 ** 3

# --- the partition derivation ------------------------------------------- #
# The GAMES partition is the one with a fixed size; Windows takes what is
# left. guest/templates/autounattend.xml.j2 creates the data partition FIRST
# so Windows Setup cannot displace it, and <Extend> only applies to the LAST
# partition created - so the derivation SUBTRACTS what Windows needs instead
# of reserving what the games want. Reversed, a small disk yields a tiny C:,
# a console that installs and then suffocates on its first Windows update.
#
# Windows settles around 70-80 GiB in service (the OS, a ~12 GiB hibernation
# file - the host's whole energy strategy depends on S4 - a ~16 GiB page file,
# the NVIDIA driver, Apollo and the agent); the rest absorbs years of
# cumulative updates and WinSxS growth.
WINDOWS_MIN_GIB = 120
# EFI (260 MiB), MSR (16 MiB) and the Recovery partition Setup carves out for
# itself, rounded up: about 1.3 GiB on the production NVMe.
PARTITION_OVERHEAD_GIB = 2
# Mirrors guest/autounattend.py's MIN_DATA_PARTITION_MB (102400 MiB), which
# refuses the answer file outright below it. Copied, not imported: see
# guest_steps.py's module docstring.
MIN_GAMES_GIB = 100


def data_partition_gib(disk_bytes: int) -> int:
    """Size of the GAMES partition, in GiB, for a disk of `disk_bytes`.

    Subtracts what Windows needs from the whole disk - see the module's
    partition comment for why that is the right direction. Refuses a disk
    that cannot leave a usable games partition rather than emitting an
    absurd one that guest/autounattend.py would reject much later.
    """
    disk_gib = int(disk_bytes) // GIB
    games = disk_gib - WINDOWS_MIN_GIB - PARTITION_OVERHEAD_GIB
    if games < MIN_GAMES_GIB:
        raise GuestBuildError(
            f"the dedicated disk holds {disk_gib} GiB: after the "
            f"{WINDOWS_MIN_GIB} GiB Windows needs and "
            f"{PARTITION_OVERHEAD_GIB} GiB of EFI/MSR/Recovery there would be "
            f"{games} GiB left for games, under the {MIN_GAMES_GIB} GiB "
            "minimum. Use a larger disk for the console.")
    return games


def disk_bytes(disk: str, hw: Mapping[str, object],
                size_of: Callable[[str], int] | None) -> int:
    """The dedicated disk's size: from `hw` if it already knows, else sysfs."""
    known = hw.get("dedicated_nvme_size_bytes") if hw else None
    if isinstance(known, int) and known > 0:
        return known
    try:
        return (size_of or sysfs_size)(disk)
    except GuestBuildError:
        raise
    except Exception as exc:    # HardwareError, OSError - named, not raw
        raise GuestBuildError(
            f"cannot read the size of {disk}: {exc}. The console's partition "
            "layout is derived from the real disk, never assumed.") from None


def sysfs_size(disk: str) -> int:
    """console.hardware.block_device_size_bytes, imported only when needed."""
    sys.path.insert(0, str(HERE))
    from hardware import block_device_size_bytes  # noqa: PLC0415

    return block_device_size_bytes(disk)
