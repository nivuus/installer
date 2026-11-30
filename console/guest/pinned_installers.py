"""The vendor installers the guest image needs, pinned by version and digest.

payload.REQUIRED_BINARIES has always demanded an NVIDIA display driver in
drivers/nvidia/ and the Apollo installer in drivers/apollo/, and build.py
refuses to build without them - but fetch_payload.py never downloaded
either. A machine installed by the package therefore stopped at `build` with
"offline payload incomplete", and the only way past was copying them in by
hand from wherever an earlier build had left them (measured on the reference
host 2026-10-08: they sat in /media/data/nivuus-win-payload, staged by hand
on 2026-08-22, and nowhere the package looks).

Both are PINNED to one release AND one sha256, unlike Steam and virtio-win:
- they are the versions the production guest runs (NVIDIA 610.88, Apollo
  0.4.6 - the 2026-08-22 files, byte-identical to what the URLs below serve,
  same Content-Length, same digest), and the guest's display path was
  measured on exactly that pair (HDR, SudoVDA, `headless_mode`: see
  docs/claude/host-cloud-gaming-apollo.md);
- Apollo 0.4.6 changed its API authentication from Basic to a cookie, which
  broke a reverse-proxy route: a driver or streamer that moves on its own is
  a regression nobody chose.
Bumping one means changing its version, URL and digest together.

smartmontools joined them on 2026-11-30, pinned for the same reason. The
console's NVMe is passed through to the guest and stays bound to vfio-pci on
the host, so smartctl INSIDE the guest is the only reader of its SMART log;
the host's MQTT agent asks it over WinRM (`smartctl -j -a /dev/sda`) and
parses its JSON, the same format it parses for the host's own disks. The
release is the official one (github.com/smartmontools/smartmontools, tag
RELEASE_7_5), its detached signature verified that day against the
smartmontools signing key 0C9577FD2C4CFCB4B9A599640A30812EFF3AEFF5. Windows'
own Get-StorageReliabilityCounter was measured on the guest the same day and
returns only temperature and wear for this disk: no error counters, no
critical warning, no power-on hours. The version is in the file name, and
provision/38-smartmontools.ps1 and smartmontools_sync.py both read it there.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PinnedInstaller:
    name: str
    subdir: str
    filename: str
    url: str
    sha256: str


NVIDIA_VERSION = "610.88"
APOLLO_VERSION = "0.4.6"
SMARTMONTOOLS_VERSION = "7.5"

PINNED = (
    PinnedInstaller(
        name="nvidia",
        subdir="nvidia",
        filename=(f"{NVIDIA_VERSION}-desktop-win10-win11-64bit-"
                  "international-dch-whql.exe"),
        url=(f"https://us.download.nvidia.com/Windows/{NVIDIA_VERSION}/"
             f"{NVIDIA_VERSION}-desktop-win10-win11-64bit-"
             "international-dch-whql.exe"),
        sha256="576a90c6f6eea47748db1defcbca1746c81fe4eb972f3132d30878778cee0b09",
    ),
    PinnedInstaller(
        name="apollo",
        subdir="apollo",
        filename=f"Apollo-{APOLLO_VERSION}.exe",
        url=("https://github.com/ClassicOldSong/Apollo/releases/download/"
             f"v{APOLLO_VERSION}/Apollo-{APOLLO_VERSION}.exe"),
        sha256="42b2aefaacb3474511517a56b96ee9f0517f30ac38b5dd2fda9fd5b478f5021a",
    ),
    PinnedInstaller(
        name="smartmontools",
        subdir="smartmontools",
        filename=f"smartmontools-{SMARTMONTOOLS_VERSION}.win32-setup.exe",
        url=("https://github.com/smartmontools/smartmontools/releases/download/"
             f"RELEASE_{SMARTMONTOOLS_VERSION.replace('.', '_')}/"
             f"smartmontools-{SMARTMONTOOLS_VERSION}.win32-setup.exe"),
        sha256="896337fcc253220614cf8cdbd5cf2321c5aa326a37a04160a672a281e6104c70",
    ),
)


def pin(name: str) -> PinnedInstaller:
    """The pinned installer called `name`; KeyError when there is none."""
    for item in PINNED:
        if item.name == name:
            return item
    raise KeyError(name)


def prune_stale(drivers_dir: Path) -> list[str]:
    """Drop installers of a version this build no longer pins.

    10-nvidia.ps1 and 25-apollo.ps1 take the FIRST `*.exe` of their
    directory, and drivers/ persists between builds: after a bump, the old
    installer would sit beside the new one and could be the one installed.
    Same defect, same answer as fetch_payload.prune_stale_retro.
    """
    removed = []
    for pin in PINNED:
        for stale in sorted((drivers_dir / pin.subdir).glob("*.exe")):
            if stale.name != pin.filename:
                stale.unlink()
                removed.append(f"{pin.subdir}/{stale.name}")
    return removed
