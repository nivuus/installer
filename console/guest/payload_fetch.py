"""Download one payload binary, check its digest, keep the TOFU manifest.

Split out of fetch_payload.py, which plans the downloads and re-exports every
name defined here. This is the leaf smartmontools_sync.py reaches too: the
same pin, the same digest check and the same manifest, whether the installer
is fetched for the image or for a guest that already exists.
"""
from __future__ import annotations

import datetime
import hashlib
import urllib.request
from dataclasses import dataclass
from pathlib import Path


class FetchError(RuntimeError):
    """Raised when a payload binary cannot be obtained."""


@dataclass(frozen=True)
class Download:
    name: str
    url: str
    dest: Path
    # Set for a release pinned by digest (pinned_installers.py): a mismatch
    # is a refusal, never a first-seen record like the moving pointers'.
    sha256: str | None = None


# Steam and the virtio-win ISO are deliberately unpinned moving pointers -
# pinning their sha256 would break the build on every upstream refresh. What
# is tracked instead is CHANGE, not a fixed value: the first digest seen for
# a path is recorded here, and any later mismatch fails loudly.
MANIFEST_NAME = "payload-manifest.txt"

# Host-side build bookkeeping that the guest never needs: the source
# virtio-win.iso (already mined for its two drivers by extract_virtio) and
# the fetch manifest. Kept under a dot-directory inside drivers_dir so
# payload._walk (which skips dot-directories) never ships either of them to
# the guest - ~700 MB of dead ISO otherwise rode along in every image.
BUILD_CACHE_DIRNAME = ".build-cache"


def load_manifest(drivers_dir: Path) -> dict[str, tuple[str, str]]:
    """Parse the trust-on-first-use manifest: relative path -> (sha256, date)."""
    path = drivers_dir / BUILD_CACHE_DIRNAME / MANIFEST_NAME
    entries: dict[str, tuple[str, str]] = {}
    if not path.exists():
        return entries
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) == 3:
            rel, digest, date = parts
            entries[rel] = (digest, date)
    return entries


def _check_manifest(drivers_dir: Path, item: Download, digest: str) -> None:
    """Record a first-seen digest, or fail loudly if it changed since."""
    manifest_path = drivers_dir / BUILD_CACHE_DIRNAME / MANIFEST_NAME
    rel = item.dest.relative_to(drivers_dir).as_posix()
    recorded = load_manifest(drivers_dir).get(rel)
    if recorded is None:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        date = datetime.date.today().isoformat()
        with open(manifest_path, "a") as fh:
            fh.write(f"{rel}\t{digest}\t{date}\n")
        return
    recorded_digest, recorded_date = recorded
    if recorded_digest != digest:
        raise FetchError(
            f"{item.name} ({rel}) changed since it was first recorded on "
            f"{recorded_date}: manifest has {recorded_digest}, got {digest}. "
            "Confirm the change is expected, then delete its entry from "
            f"{manifest_path} and re-run to accept the new digest."
        )


def fetch(item: Download, drivers_dir: Path) -> str:
    """Download one item unless it is already there. Returns its sha256.

    dest.exists() must mean "complete": the stream lands in a sibling
    `.part` file first and is only moved onto dest once fully written, so a
    Ctrl-C (or any interruption) mid-download can never leave a truncated
    file at dest for a later run to mistake for "already fetched".
    """
    item.dest.parent.mkdir(parents=True, exist_ok=True)
    if not item.dest.exists():
        print(f"fetching {item.name} <- {item.url}")
        part = item.dest.with_name(item.dest.name + ".part")
        completed = False
        try:
            with urllib.request.urlopen(item.url, timeout=120) as resp, \
                 open(part, "wb") as out:
                while chunk := resp.read(1 << 20):
                    out.write(chunk)
            completed = True
        except OSError as exc:
            raise FetchError(f"cannot fetch {item.name}: {exc}") from exc
        finally:
            if not completed:
                part.unlink(missing_ok=True)
        part.replace(item.dest)
    else:
        print(f"keeping existing {item.dest}")
    digest = hashlib.sha256()
    with open(item.dest, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    hexdigest = digest.hexdigest()
    if item.sha256 is not None and hexdigest != item.sha256:
        raise FetchError(
            f"{item.name} ({item.dest}) has sha256 {hexdigest}, but this "
            f"package pins {item.sha256}: the file is not the pinned release. "
            "Delete it to download the pinned one, or bump the pin.")
    _check_manifest(drivers_dir, item, hexdigest)
    return hexdigest
