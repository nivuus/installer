"""Block devices seen through sysfs: their PCI address, their size, the host root.

The bridge between a /dev/... path the wizard hands back and the PCI address
passthrough needs, in both directions, plus the size the guest's partitions
are computed from. Every read honours NIVUUS_SYSFS_BLOCK (see
_sysfs_block_root) so the suites can describe a machine that is not theirs.
"""
from __future__ import annotations

import os
from typing import Optional

from hw_probe import HardwareError, _read_int, _run


def _whole_disk_name(name: str, sysfs_root: str = "/sys/class/block") -> str:
    """Get the whole-disk name from a device name (partition or disk).

    Uses sysfs to detect whether the device is a partition:
    - If <sysfs_root>/<name>/partition exists, extract parent disk name
    - Otherwise, the name already is the whole disk

    `sysfs_root` defaults to the real sysfs location; tests point it at a
    fake tree so this stays testable without depending on the machine it
    runs on. Falls back to returning the name unchanged on any sysfs error
    or if the node does not exist at all.
    """
    try:
        partition_file = os.path.join(sysfs_root, name, "partition")
        if os.path.exists(partition_file):
            # It's a partition; find the parent disk
            # Resolve the symlink to get the sysfs path, then go up one level
            sysfs_path = os.path.realpath(os.path.join(sysfs_root, name))
            parent_path = os.path.dirname(sysfs_path)
            return os.path.basename(parent_path)
        else:
            # No partition file; this is already the whole disk (or the node
            # does not exist at all)
            return name
    except OSError:
        # Fall back to returning the name unchanged on any error
        return name


SYSFS_BLOCK_ENV = "NIVUUS_SYSFS_BLOCK"


def _sysfs_block_root() -> str:
    """Root of the sysfs block tree, overridable for tests.

    The tests must be able to describe a machine that is not the one running
    them - a live ISO, a host whose root cannot be traced - and a block tree
    is the one input that cannot be captured as text the way `lspci` output
    can. NIVUUS_SYSFS_BLOCK is the same kind of seam
    installer/common/progress.py already exposes through NIVUUS_PROGRESS_DIR.
    Production never sets it.
    """
    return os.environ.get(SYSFS_BLOCK_ENV) or "/sys/block"


def _device_to_pci_address(device: str,
                           sysfs_root: Optional[str] = None) -> Optional[str]:
    """Resolve a block device name to its PCI address, or None."""
    root = sysfs_root or _sysfs_block_root()
    try:
        target = os.path.realpath(os.path.join(root, device, "device", "device"))
    except OSError:
        return None
    tail = os.path.basename(target)
    return tail if tail.count(":") == 2 else None


def block_device_for_pci_address(address: str,
                                 sysfs_root: Optional[str] = None) -> Optional[str]:
    """The block device name backed by `address`, or None if none is found.

    The reverse of `_device_to_pci_address()`. resolve.py needs this only
    when the passthrough NVMe was AUTO-SELECTED - no `dedicated_nvme` answer
    to start a size lookup from, only the PCI address `passthrough_nvme()`
    picked. Like `_device_to_pci_address`, this only finds anything while
    the device is still bound to a driver that exposes a block device under
    `sysfs_root`; once vfio-pci owns it there is nothing here to walk, which
    is exactly why the size lookup that uses this must be best-effort, never
    a refusal on its own (see resolve.py's dedicated_nvme_size_bytes()).
    """
    root = sysfs_root or _sysfs_block_root()
    try:
        names = os.listdir(root)
    except OSError:
        return None
    for name in sorted(names):
        if _device_to_pci_address(name, root) == address:
            return name
    return None


def host_root_pci_addresses() -> Optional[set[str]]:
    """PCI addresses of all controllers backing the host's root filesystem.

    Returns a set of PCI addresses (e.g., {'0000:02:00.0'}), or None if the
    root device cannot be traced.

    Handles LVM by walking /sys/block/dm-X/slaves/ to find all backing devices,
    then resolves each to its PCI address. Returns None if no backing devices
    are found or if any cannot be resolved to a PCI address.
    """
    src = _run(["findmnt", "-no", "SOURCE", "/"])
    if not src:
        return None

    backing_devices = set()

    # Direct block device: try to extract the disk name from the source.
    if src.startswith("/dev/") and not src.startswith("/dev/mapper/"):
        # Handle block devices directly (e.g., /dev/nvme0n1p3, /dev/sda1)
        # Get the whole disk name (handles both partition and whole-disk names)
        disk = os.path.basename(src)
        disk = _whole_disk_name(disk)
        addr = _device_to_pci_address(disk)
        if addr:
            backing_devices.add(addr)
        else:
            return None
    else:
        # Device mapper (LVM): walk /sys/block/dm-X/slaves/ to find all backing devices
        # Extract the dm device number from the major:minor of the mapped device
        try:
            device_stat = os.stat(src)
            major = os.major(device_stat.st_rdev)
            minor = os.minor(device_stat.st_rdev)
            # Device mapper devices have major 254
            if major != 254:
                return None
            dm_path = f"/sys/block/dm-{minor}/slaves"
            if not os.path.isdir(dm_path):
                return None
            # Walk all slaves to find backing devices
            for slave in os.listdir(dm_path):
                # Each slave is a symlink to the backing device
                # E.g., nvme0n1p3, sda1, etc.
                disk = _whole_disk_name(slave)
                addr = _device_to_pci_address(disk)
                if addr:
                    backing_devices.add(addr)
                else:
                    # If any backing device cannot be resolved, fail safely
                    return None
        except (OSError, TypeError):
            return None

    return backing_devices if backing_devices else None


def pci_address_for_device(path: str,
                           sysfs_root: Optional[str] = None) -> str | None:
    """PCI address of the controller behind a /dev/... block device, or None.

    The wizard hands back a device PATH; passthrough needs a PCI ADDRESS, and
    nothing in the returned controller dict bridges the two. A partition is
    resolved to its whole disk first, because /sys/block only knows the latter.
    """
    name = _whole_disk_name(os.path.basename(path.rstrip("/")))
    return _device_to_pci_address(name, sysfs_root)


def block_device_size_bytes(device: str, sysfs_root: Optional[str] = None) -> int:
    """Size in bytes of a block device, read from sysfs - never assumed.

    `activate` sizes the guest's partitions from the REAL size of the
    dedicated disk, not a hardcoded figure; this is the one read that number
    comes from. resolve.py also calls this, best-effort, at resolve time -
    see its dedicated_nvme_size_bytes(). `sysfs_root` defaults through
    `_sysfs_block_root()` (honouring NIVUUS_SYSFS_BLOCK) rather than a bare
    "/sys/block" literal, the same seam `_device_to_pci_address` already
    uses - both read the same fake sysfs tree in tests, and a caller that
    overrides one without the other would silently read two different
    trees.

    `/sys/block/<disk>/size` is ALWAYS expressed in 512-byte sectors,
    whatever the disk's physical sector size - a 4 KiB-formatted NVMe still
    reports here in units of 512. Multiplying by the physical sector size
    would claim eight times the truth; the factor is always 512.

    Passthrough hands the guest the WHOLE PCI device, so a partition name
    (e.g. nvme1n1p1) must resolve to its parent disk before reading `size`.
    Unlike /sys/class/block - a flat symlink farm that `_whole_disk_name`
    resolves via its `partition` marker file plus a realpath walk - /sys/block
    nests a disk's partitions as real subdirectories of the disk itself
    (`/sys/block/nvme1n1/nvme1n1p1/`), with no entry for the partition at the
    top level at all. `_whole_disk_name`'s flat-tree lookup therefore cannot
    answer this, so the parent is found here by directory containment instead:
    a name that exists directly under `sysfs_root` is already the whole disk;
    otherwise it is looked up one level down, inside each disk directory.

    Raises HardwareError if the device cannot be found under `sysfs_root`, or
    if its `size` file cannot be read.
    """
    sysfs_root = sysfs_root or _sysfs_block_root()
    name = os.path.basename(device.rstrip("/"))

    disk_dir = os.path.join(sysfs_root, name)
    if not os.path.isdir(disk_dir):
        disk_dir = None
        try:
            disks = os.listdir(sysfs_root)
        except OSError:
            disks = []
        for disk in disks:
            if os.path.isdir(os.path.join(sysfs_root, disk, name)):
                disk_dir = os.path.join(sysfs_root, disk)
                break
        if disk_dir is None:
            raise HardwareError(
                f"block device not found in sysfs: {device} "
                f"(looked under {sysfs_root})")

    sectors = _read_int(os.path.join(disk_dir, "size"))
    if sectors is None:
        raise HardwareError(f"cannot read size for {device} under {disk_dir}")
    return sectors * 512
