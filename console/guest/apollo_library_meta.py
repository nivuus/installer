"""Steam's own metadata for an installed app: is it a game, and its cover.

The guest cannot answer either question. appmanifest_*.acf carries no type,
and Steam's local metadata cache (appcache/appinfo.vdf) is not durable: a
Steam client update emptied it on the production guest on 2026-12-01. The
Store API is no substitute: it answers "success 15" both for a tool
(Steamworks Common Redistributables) and for a delisted game (DiRT Showdown),
so it cannot tell them apart. api.steamcmd.net serves Steam's PICS appinfo -
the same record Steam uses to hide tools from its own library - for any
appid, delisted or not, with no key.

Answers are cached on the host for CACHE_TTL_S: types and covers change
rarely, and a cached answer keeps the library intact while the service is
down. An app with no answer at all is LEFT OUT of this pass and named in the
journal - publishing it blind could put a redistributable in Moonlight - and
the next pass asks again.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

INFO_URL = "https://api.steamcmd.net/v1/info/{appid}"
ASSET_URL = "https://shared.steamstatic.com/store_item_assets/steam/apps/{appid}/{path}"
CACHE_DEFAULT = "/var/lib/nivuus/apollo-library/steam-meta.json"
CACHE_TTL_S = 30 * 24 * 3600
TIMEOUT_S = 20


class AppMeta(dict):
    """{"type": "game"|"tool"|..., "cover": url or None, "at": epoch}."""


def parse_info(appid: str, payload: dict) -> AppMeta | None:
    """Read type and portrait cover out of one steamcmd.net answer."""
    if payload.get("status") != "success":
        return None
    common = ((payload.get("data") or {}).get(str(appid)) or {}).get("common") or {}
    kind = str(common.get("type") or "").lower()
    if not kind:
        return None
    capsule = ((common.get("library_assets_full") or {}).get("library_capsule") or {})
    path = None
    for size in ("image2x", "image"):
        images = capsule.get(size) or {}
        path = images.get("english") or next(iter(images.values()), None)
        if path:
            break
    cover = ASSET_URL.format(appid=appid, path=path) if path else None
    return AppMeta(type=kind, cover=cover)


class MetaCache:
    """Steam metadata by appid, fetched once and kept CACHE_TTL_S."""

    def __init__(self, path: str | None = None, fetch=None, now=time.time):
        self.path = Path(path or os.environ.get("NIVUUS_APOLLO_META") or CACHE_DEFAULT)
        self._fetch = fetch or _fetch_info
        self._now = now
        self._data = self._load()
        self.failures: dict[str, str] = {}

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            # A corrupt cache costs one round of fetches, never the library.
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, appid: str) -> AppMeta | None:
        cached = self._data.get(appid)
        if cached and self._now() - float(cached.get("at", 0)) < CACHE_TTL_S:
            return AppMeta(cached)
        try:
            meta = parse_info(appid, self._fetch(appid))
        except Exception as exc:  # noqa: BLE001 - reported per app, never swallowed
            meta, why = None, f"{type(exc).__name__}: {exc}"
        else:
            why = "no type in Steam's answer"
        if meta is None:
            if cached:
                # Stale beats absent: the type of an app does not change.
                return AppMeta(cached)
            self.failures[appid] = why
            return None
        meta["at"] = self._now()
        self._data[appid] = dict(meta)
        return meta

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self._data, indent=1, sort_keys=True) + "\n",
                       encoding="utf-8")
        os.replace(tmp, self.path)


def _fetch_info(appid: str) -> dict:
    import requests
    resp = requests.get(INFO_URL.format(appid=appid), timeout=TIMEOUT_S,
                        headers={"User-Agent": "nivuus-apollo-library"})
    resp.raise_for_status()
    return resp.json()
