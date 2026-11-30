"""The two virtio-win drivers the guest needs, mined out of the vendor ISO.

Split out of fetch_payload.py, which downloads the ISO (VIRTIO_ISO_URL) into
the build cache, calls extract_virtio() and re-exports every name defined
here.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from payload_fetch import FetchError

# virtio-win is fetched as a whole ISO and mined for two drivers: the stable
# repository publishes no per-driver artifact.
VIRTIO_ISO_URL = ("https://fedorapeople.org/groups/virt/virtio-win/"
                  "direct-downloads/stable-virtio/virtio-win.iso")

# w11/amd64 is the 24H2 driver set; the guest is build 26100.
VIRTIO_MEMBERS = {"netkvm": "NetKVM/w11/amd64", "viofs": "viofs/w11/amd64"}


def flatten_extracted(nested_root: Path, dest: Path) -> None:
    """Flatten a just-extracted tree from nested_root into dest.

    Refuses (raises FetchError) rather than silently overwrite when two
    files share a basename, and refuses any file that resolves outside dest
    - a defensive check against a malicious archive using a symlink to
    escape the destination during extraction.
    """
    dest_resolved = dest.resolve()
    seen: dict[str, Path] = {}
    for path in sorted(nested_root.rglob("*")):
        if not path.is_file():
            continue
        resolved = path.resolve()
        if resolved != dest_resolved and dest_resolved not in resolved.parents:
            raise FetchError(f"extracted path escapes {dest}: {path} -> {resolved}")
        if path.name in seen:
            raise FetchError(
                f"extracted files collide on the name {path.name!r}: "
                f"{seen[path.name]} and {path}"
            )
        seen[path.name] = path
        path.replace(dest / path.name)


def extract_virtio(iso: Path, drivers_dir: Path) -> None:
    """Pull NetKVM and viofs out of the virtio-win ISO with 7z."""
    for name, member in VIRTIO_MEMBERS.items():
        dest = drivers_dir / "virtio" / name
        dest.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            ["7z", "x", "-y", f"-o{dest}", str(iso), f"{member}/*"],
            text=True, capture_output=True)
        if proc.returncode != 0:
            raise FetchError(f"cannot extract {member} from {iso}: "
                             f"{proc.stderr.strip()}")
        # 7z recreates the archive tree; flatten it so the guest step can
        # point at one directory instead of guessing the vendor's layout.
        nested_root = dest / member.split("/")[0]
        if nested_root.is_dir():
            flatten_extracted(nested_root, dest)
    print(f"extracted {', '.join(VIRTIO_MEMBERS)} from {iso.name}")
