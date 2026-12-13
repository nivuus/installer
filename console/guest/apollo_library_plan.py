"""What a pass publishes: the games, their covers, and the apps.json text.

Split from apollo_library_sync.py, which only orchestrates a pass (domain
state, WinRM, Apollo's reload). Everything here is computed from what the
guest returned, so it is tested without a guest.
"""
from __future__ import annotations

import base64
import dataclasses
import json

import apollo
import apollo_library as lib
from apollo_library_badges import Badges
from apollo_library_meta import MetaCache
from retro_sync_guest import GuestError

FIXED_UUIDS = {a["uuid"] for a in json.loads(apollo.render_apps(apollo.ApolloParams()))["apps"]}


def log(level: str, message: str) -> None:
    prefix = {"error": "<3>", "warning": "<4>", "info": "<6>"}[level]
    print(f"{prefix}apollo-library: {message}", flush=True)


def collect_games(inventory: dict, meta: MetaCache, badges: Badges | None = None) -> list[lib.Game]:
    badges = badges or Badges()
    games: dict[str, lib.Game] = {}
    apps = lib.installed_apps([base64.b64decode(m).decode("utf-8", "replace")
                               for m in inventory.get("manifests") or []])
    for appid, name in apps.items():
        info = meta.get(appid)
        if info is None:
            log("warning", f"'{name}' ({appid}) left out this pass: Steam's metadata is "
                           f"unreachable ({meta.failures.get(appid)})")
        elif info["type"] == "game":
            games[f"steam-{appid}"] = lib.steam_game(appid, name, info.get("cover"))
    for user in inventory.get("users") or []:
        grid = set(user.get("grid") or [])
        for entry in lib.parse_shortcuts(base64.b64decode(user["shortcuts"])):
            game = lib.shortcut_game(entry, grid, user["grid_dir"])
            if game and game.key not in games:
                system = lib.shortcut_system(entry) if game.cover_file else None
                badge = badges.tag(system)
                if not badge and badges.failed(system):
                    # The logo only failed to arrive: no cover is drawn this
                    # pass, the entry keeps the one it has (render()).
                    game = dataclasses.replace(game, cover_file=None)
                games[game.key] = dataclasses.replace(game, badge=badge)
    for system, why in badges.failures.items():
        log("warning", f"{system}: {why} - those covers are left as they are this pass")
    return sorted(games.values(), key=lambda g: g.name.casefold())


def cover_jobs(games: list[lib.Game], badges: Badges | None = None) -> list[dict]:
    badges = badges or Badges()
    jobs = []
    for g in games:
        job = {"dest": lib.cover_path(g)}
        if g.cover_url:
            job["url"] = g.cover_url
        elif g.cover_file:
            job["file"] = g.cover_file
        else:
            continue
        if g.badge:
            job["badge"] = badges.png_b64(g.badge)
        jobs.append(job)
    return jobs


def owner_entries(current: str | None) -> list[dict]:
    """Entries the owner made in Apollo's web UI: neither fixed nor generated."""
    if not current:
        return []
    try:
        apps = json.loads(current).get("apps") or []
    except ValueError as exc:
        raise GuestError(f"the guest's apps.json is not JSON ({exc}); fix or remove it") from exc
    return [a for a in apps if isinstance(a, dict)
            and a.get("uuid") not in FIXED_UUIDS and not lib.is_generated(a)]


def render(games: list[lib.Game], covers: dict, kept: list[dict], current: str | None = None) -> str:
    """apps.json text. An entry whose cover was not made this pass keeps the
    image-path it already has: a transient failure (a CDN, a logo) must not
    swap a cover for Apollo's default image and back."""
    previous = {}
    for app in (json.loads(current).get("apps") or []) if current else []:
        if isinstance(app, dict) and app.get("image-path"):
            previous[app.get("uuid")] = app["image-path"]
    extra = []
    for g in games:
        entry = lib.app_entry(g, covers.get(lib.cover_path(g)) in ("made", "kept"))
        if "image-path" not in entry and lib.app_uuid(g) in previous:
            entry = {"name": entry["name"], "uuid": entry["uuid"],
                     "image-path": previous[lib.app_uuid(g)],
                     **{k: v for k, v in entry.items() if k not in ("name", "uuid")}}
        extra.append(entry)
    return apollo.render_apps(apollo.ApolloParams(), extra + kept)
