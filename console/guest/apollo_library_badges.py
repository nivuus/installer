"""The console logo drawn in the bottom-left corner of an emulated game's cover.

The logos are ES-DE's colour system logos (gitlab.com/es-de/themes/system-logos,
system-logo-color/<name>.svg), pinned to one commit. They are FETCHED, never
vendored: that repository states no licence and the logos are their makers'
trademarks, so this repository does not redistribute them - like a Steam
capsule, a logo is downloaded to this host and drawn on the owner's console.

The SVG is rasterised here with rsvg-convert (librsvg2-bin): System.Drawing on
the guest has no SVG reader. The PNG is cached under the pinned commit, so a
pass with nothing new downloads nothing.

Keyed by retro's system id (shortcut_system); ES_DE_NAMES maps the few ids ES-DE
spells differently. A system ES-DE has no logo for (ps5, measured 2026-12-13)
gets no badge.

The badge's identity is "<system>-<digest>", the digest covering the PNG and
BADGE_STYLE. It is part of the cover's FILE NAME, so a new logo or a new way of
drawing it (apollo-library-covers.ps1) makes a new cover instead of rewriting
one: Apollo derives the Moonlight id from the cover's bytes.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import subprocess
import tarfile
import time
from pathlib import Path

import requests

LOGOS_COMMIT = "6344e492f2e164785640320603d7cbc9c303856c"
LOGOS_DIR = "system-logo-color"
# ONE archive of the folder, not one request per logo: gitlab.com answers 429
# to a burst of raw-file requests (measured 2026-12-13, 10 of 23 refused).
LOGOS_ARCHIVE = ("https://gitlab.com/api/v4/projects/es-de%2Fthemes%2Fsystem-logos/"
                 f"repository/archive.tar.gz?sha={LOGOS_COMMIT}&path={LOGOS_DIR}")
CACHE_DIR = Path(os.environ.get("NIVUUS_APOLLO_BADGES",
                                "/var/lib/nivuus/apollo-library/badges")) / LOGOS_COMMIT
# retro id -> ES-DE file name, where they differ.
ES_DE_NAMES = {"gamecube": "gc", "vita": "psvita"}
# Systems ES-DE has no logo for: not fetched at every pass only to 404.
NO_LOGO = {"ps5"}
RASTER_HEIGHT = 160
# A 429 without a usable Retry-After: wait this long before asking again.
DEFAULT_BACKOFF_S = 3600
# Bump whenever apollo-library-covers.ps1 draws the badge differently.
BADGE_STYLE = "3"


class BadgeError(RuntimeError):
    pass


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__(f"gitlab.com asks to wait {retry_after} s (429)")
        self.retry_after = retry_after


def _fetch_archive() -> bytes:
    resp = requests.get(LOGOS_ARCHIVE, timeout=60,
                        headers={"User-Agent": "nivuus-apollo-library"})
    if resp.status_code == 429:
        try:
            wait = int(resp.headers.get("Retry-After", ""))
        except ValueError:
            wait = DEFAULT_BACKOFF_S
        raise RateLimited(max(wait, 60))
    resp.raise_for_status()
    return resp.content


def _svgs(archive: bytes) -> dict[str, bytes]:
    """name -> SVG, from the folder archive (<prefix>/system-logo-color/<name>.svg)."""
    out = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar.getmembers():
            parts = member.name.split("/")
            if member.isfile() and len(parts) >= 2 and parts[-2] == LOGOS_DIR \
                    and parts[-1].endswith(".svg"):
                out[parts[-1][:-4]] = tar.extractfile(member).read()
    return out


def _rasterise(svg: bytes) -> bytes:
    proc = subprocess.run(["rsvg-convert", "-h", str(RASTER_HEIGHT), "-f", "png"],
                          input=svg, capture_output=True, timeout=60)
    if proc.returncode != 0:
        raise BadgeError(f"rsvg-convert failed: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout


class Badges:
    """Logos as PNG, from the cached archive; `failures` says why one is missing.

    `failed(system)` is distinct from "no logo": the caller must not draw a
    cover without a badge that only failed to arrive, or the cover - hence the
    Moonlight id - would change twice instead of once."""

    def __init__(self, cache_dir: Path = CACHE_DIR, fetch=_fetch_archive, rasterise=_rasterise,
                 now=time.time):
        self.cache_dir, self.fetch, self.rasterise, self.now = Path(cache_dir), fetch, rasterise, now
        self._svg: dict[str, bytes] | None = None
        self._png: dict[str, bytes | None] = {}
        self.failures: dict[str, str] = {}

    def _archive(self) -> dict[str, bytes] | None:
        if self._svg is None and "archive" not in self.failures:
            path = self.cache_dir / "logos.tar.gz"
            # A 429 is honoured across passes: the timer runs every 5 min, and
            # asking again before Retry-After only prolongs the block
            # (measured 2026-12-13: polled, it stayed refused for an hour).
            gate = self.cache_dir / "not-before"
            try:
                if not path.is_file():
                    not_before = float(gate.read_text()) if gate.is_file() else 0.0
                    if self.now() < not_before:
                        self.failures["archive"] = (
                            "ES-DE logos: gitlab.com rate-limited this host, next try at "
                            + time.strftime("%H:%M", time.localtime(not_before)))
                        return None
                    try:
                        blob = self.fetch()
                    except RateLimited as exc:
                        gate.parent.mkdir(parents=True, exist_ok=True)
                        gate.write_text(str(self.now() + exc.retry_after))
                        raise
                    gate.unlink(missing_ok=True)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = path.with_suffix(".tmp")
                    tmp.write_bytes(blob)
                    tmp.replace(path)
                self._svg = _svgs(path.read_bytes())
            except (requests.RequestException, OSError, tarfile.TarError, RateLimited) as exc:
                self.failures["archive"] = f"ES-DE logos unavailable: {exc}"
        return self._svg

    def failed(self, system: str | None) -> bool:
        if not system or system in NO_LOGO or self._png.get(system) is not None:
            return False
        return system in self.failures or "archive" in self.failures

    def _logo(self, system: str) -> bytes | None:
        if system in self._png:
            return self._png[system]
        png = None
        name = ES_DE_NAMES.get(system, system)
        path = self.cache_dir / f"{name}.png"
        if path.is_file():
            png = path.read_bytes()
        elif system not in NO_LOGO:
            svg = (self._archive() or {}).get(name)
            if svg is not None:
                try:
                    png = self.rasterise(svg)
                    tmp = path.with_suffix(".tmp")
                    tmp.write_bytes(png)
                    tmp.replace(path)
                except (OSError, BadgeError) as exc:
                    self.failures[system] = str(exc)
        self._png[system] = png
        return png

    def tag(self, system: str | None) -> str:
        """"<system>-<digest>", or "" when there is no logo for it (yet)."""
        png = self._logo(system) if system else None
        if png is None:
            return ""
        digest = hashlib.sha256(BADGE_STYLE.encode() + png).hexdigest()[:8]
        return f"{system}-{digest}"

    def png_b64(self, tag: str) -> str:
        png = self._logo(tag.rsplit("-", 1)[0])
        if png is None:
            raise KeyError(f"no logo for badge {tag!r}")
        return base64.b64encode(png).decode("ascii")
