"""The Steam library as Apollo applications: one Moonlight entry per game.

Pure functions only - no WinRM, no network, no clock - so every rule below is
tested on bytes. apollo_library_sync.py feeds them what the guest holds.

WHAT COUNTS AS A GAME. Steam is the single source: the installed apps of
every library folder (appmanifest_*.acf) plus the non-Steam shortcuts of
every Steam user (shortcuts.vdf). The emulated games are shortcuts, written
there by `retro sync`, so they arrive here with no knowledge of retro at all,
and a console without retrogaming loses nothing. An installed app is a game
only when Steam's own metadata types it "game": appmanifest carries no type,
and Steamworks Common Redistributables (a "tool") is installed like any game.

HOW A GAME IS LAUNCHED. Every entry keeps the split the two fixed entries of
apps.json.j2 depend on - read that header before changing it:
  * "detached" runs steam-launch.ps1 -Mode Game -Uri steam://rungameid/<id>.
    Steam starts outside Apollo's process group, after the virtual display
    exists, so a disconnect never kills the game and CEF renders on the GPU;
  * "cmd" runs game-session.ps1, which only WATCHES the game. Its exit ends
    the Moonlight session: quitting the game closes the stream;
  * "prep-cmd" has only an "undo", game-session.ps1 -Close: Apollo runs it
    when the app is terminated (Quit in Moonlight, another entry started),
    never on a plain disconnect, so quitting the stream closes the game.

IDENTITIES THAT MUST NOT MOVE. The uuid is uuid5 of the same namespace as the
fixed entries, over "steam:<appid>" or "shortcut:<appid>": never the display
name, which Steam or retro may rename. The Moonlight id is computed by Apollo
from the name and the cover's bytes, so a cover file is written once and kept.
"""
from __future__ import annotations

import base64
import re
import uuid
from dataclasses import dataclass

import vdf

# apps.json.j2: uuid5(uuid5(NAMESPACE_URL, 'https://nivuus.local/apollo/apps'), ...)
APPS_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://nivuus.local/apollo/apps")

APOLLO_DIR = r"C:\nivuus\apollo"
COVERS_DIR = r"D:\state\apollo\covers"
# Steam's own flag for "fully installed"; an app still downloading has it unset.
STATE_FULLY_INSTALLED = 4
# A non-Steam shortcut's 64-bit game id: its 32-bit appid in the high half,
# and 0x02000000 (the "shortcut" type) in the low half. This is the id
# steam://rungameid/ takes and the one Steam's own desktop shortcuts carry.
SHORTCUT_GAMEID_LOW = 0x02000000

_PS = ("powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden "
       "-File " + APOLLO_DIR + "\\")


@dataclass(frozen=True)
class Game:
    key: str            # "steam-<appid>" / "shortcut-<appid>": cover file name, uuid seed
    name: str
    rungameid: str
    watch_args: str     # game-session.ps1 arguments
    cover_url: str | None = None
    cover_file: str | None = None   # a local image on the guest
    badge: str = ""     # "<system>-<digest>" when the cover carries a console badge


class LibraryError(ValueError):
    """A Steam file the guest returned cannot be read."""


def parse_manifest(text: str) -> dict:
    try:
        state = vdf.loads(text, mapper=dict).get("AppState")
    except (SyntaxError, ValueError) as exc:
        raise LibraryError(f"unreadable appmanifest: {exc}") from exc
    if not isinstance(state, dict) or "appid" not in state:
        raise LibraryError("appmanifest without AppState/appid")
    return state


def installed_apps(manifests: list[str]) -> dict[str, str]:
    """appid -> name of every FULLY installed app, from appmanifest texts."""
    apps = {}
    for text in manifests:
        state = parse_manifest(text)
        if int(state.get("StateFlags", "0")) & STATE_FULLY_INSTALLED:
            apps[str(state["appid"])] = state.get("name") or str(state["appid"])
    return apps


def parse_shortcuts(blob: bytes) -> list[dict]:
    try:
        data = vdf.binary_loads(blob, mapper=dict)
    except (SyntaxError, ValueError, KeyError) as exc:
        raise LibraryError(f"unreadable shortcuts.vdf: {exc}") from exc
    # Key case varies across Steam versions (AppName/appname, Exe/exe).
    out = []
    for entry in (data.get("shortcuts") or {}).values():
        low = {k.lower(): v for k, v in entry.items()}
        if int(low.get("ishidden", 0)):
            continue
        out.append(low)
    return out


def shortcut_appid(entry: dict) -> int:
    """The unsigned 32-bit appid: binary VDF stores it as a signed int32."""
    return int(entry["appid"]) & 0xFFFFFFFF


def shortcut_rungameid(appid: int) -> str:
    return str((appid << 32) | SHORTCUT_GAMEID_LOW)


def _b64(text: str) -> str:
    """UTF-16LE base64: the form PowerShell decodes with [Text.Encoding]::Unicode.

    A launch line carries quotes, spaces and any script a ROM name uses; as
    base64 it crosses cmd.exe and PowerShell's own parser untouched."""
    return base64.b64encode(text.encode("utf-16-le")).decode("ascii")


def watch_command_line(entry: dict) -> str:
    """What game-session.ps1 looks for in a process command line.

    The launch options when there are some - they name the ROM, so two games
    sharing retro-launch.exe are told apart - else the executable path."""
    opts = (entry.get("launchoptions") or "").strip()
    return opts or (entry.get("exe") or "").strip().strip('"')


# retro writes "<emulator>.<system> <rom>" as launch options (retro-launch.exe).
_RETRO_TARGET = re.compile(r"^([a-z0-9]+)\.([a-z0-9]+)(?:\s|$)")


def shortcut_system(entry: dict) -> str | None:
    """The system id of an emulated game ("saturn", "switch"), else None.

    Read from the launch options, never from the owner/system tags: those
    are display words in the owner's language, the id is retro's own key."""
    m = _RETRO_TARGET.match((entry.get("launchoptions") or "").strip())
    return m.group(2) if m else None


def steam_game(appid: str, name: str, cover_url: str | None) -> Game:
    return Game(key=f"steam-{appid}", name=name, rungameid=appid,
                watch_args=f"-SteamAppId {appid}", cover_url=cover_url)


def shortcut_game(entry: dict, grid_files: set[str], grid_dir: str) -> Game | None:
    name = (entry.get("appname") or "").strip()
    match = watch_command_line(entry)
    if not name or not match:
        return None
    appid = shortcut_appid(entry)
    cover = next((f for f in (f"{appid}p.png", f"{appid}p.jpg") if f in grid_files), None)
    return Game(key=f"shortcut-{appid}", name=name, rungameid=shortcut_rungameid(appid),
                watch_args=f"-MatchB64 {_b64(match)}",
                cover_file=f"{grid_dir}\\{cover}" if cover else None)


def app_uuid(game: Game) -> str:
    kind, _, ident = game.key.partition("-")
    return str(uuid.uuid5(APPS_NAMESPACE, f"{kind}:{ident}"))


def cover_path(game: Game) -> str:
    """The badge is part of the name: a different badge is a different file,
    never a rewrite of one a client already pinned (see the module header)."""
    suffix = f".{game.badge}" if game.badge else ""
    return f"{COVERS_DIR}\\{game.key}{suffix}.png"


def app_entry(game: Game, has_cover: bool) -> dict:
    """One apps.json application, in the exact shape of the fixed entries."""
    entry = {"name": game.name, "uuid": app_uuid(game)}
    if has_cover:
        entry["image-path"] = cover_path(game)
    entry.update({
        "virtual-display": True,
        "detached": [f"{_PS}steam-launch.ps1 -Mode Game -Uri steam://rungameid/{game.rungameid}"],
        "cmd": f"{_PS}game-session.ps1 {game.watch_args}",
        # Quit in Moonlight closes the game too; a disconnect does not. No
        # "do": Apollo waits for a do command before it launches anything.
        "prep-cmd": [{"do": "", "undo": f"{_PS}game-session.ps1 {game.watch_args} -Close",
                      "elevated": False}],
        "allow-client-commands": False,
    })
    return entry


GENERATED_MARK = re.compile(r"\\game-session\.ps1 ")


def is_generated(entry: dict) -> bool:
    """An entry this module wrote: its tracked command is game-session.ps1."""
    return bool(GENERATED_MARK.search(str(entry.get("cmd") or "")))
