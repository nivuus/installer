#!/usr/bin/env python3
"""apollo_library*: one Moonlight entry per Steam game (emulated ones included).

Run: python3 console/tests/test_console_apollo_library.py
"""
import base64
import json
import pathlib
import sys
import tempfile
from types import SimpleNamespace

import vdf

REPO = pathlib.Path(__file__).resolve().parents[2]
GUEST = REPO / "console" / "guest"
sys.path.insert(0, str(GUEST))
sys.path.insert(0, str(REPO / "console"))

import apollo  # noqa: E402
import apollo_library as lib  # noqa: E402
import apollo_library_meta as meta_mod  # noqa: E402
import apollo_library_plan as plan  # noqa: E402
from apollo_library_badges import BADGE_STYLE, Badges  # noqa: E402
import apollo_library_sync as sync  # noqa: E402
from apollo_library_guest import ApolloError, GUEST_SCRIPTS  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


def manifest(appid, name, flags=4):
    return (f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"name"\t\t"{name}"\n'
            f'\t"StateFlags"\t\t"{flags}"\n}}\n')


# --- Installed apps: only FULLY installed ones (StateFlags bit 4).
apps = lib.installed_apps([manifest(10, "Done"), manifest(20, "Downloading", 1026),
                           manifest(30, "Expédition 33 — ドリーム", 6)])
check("only fully installed apps", sorted(apps), ["10", "30"])
check("non-ASCII names survive", apps["30"], "Expédition 33 — ドリーム")

# --- Shortcuts: binary VDF, signed appid, hidden ones skipped, key case.
blob = vdf.binary_dumps({"shortcuts": {
    "0": {"appid": -1361632249, "AppName": "Space Invaders (Atari 2600)",
          "Exe": '"D:\\Emulation\\_launcher\\retro-launch.exe"',
          "LaunchOptions": 'retroarch.atari2600 "G:\\Games\\Atari\\2600\\Space Invaders.a26"',
          "IsHidden": 0},
    "1": {"appid": 5, "appname": "Hidden", "exe": "x.exe", "IsHidden": 1},
}})
shortcuts = lib.parse_shortcuts(blob)
check("hidden shortcut skipped", len(shortcuts), 1)
check("signed int32 appid read unsigned", lib.shortcut_appid(shortcuts[0]), 2933335047)
check("shortcut rungameid (appid<<32 | 0x02000000)",
      lib.shortcut_rungameid(2933335047), "12598578095109177344")
g = lib.shortcut_game(shortcuts[0], {"2933335047p.png"}, r"D:\grid")
check("portrait grid image chosen", g.cover_file, r"D:\grid\2933335047p.png")
check("watch string = launch options, UTF-16LE base64",
      base64.b64decode(g.watch_args.split()[-1]).decode("utf-16-le"),
      'retroarch.atari2600 "G:\\Games\\Atari\\2600\\Space Invaders.a26"')
check("no grid image, no cover", lib.shortcut_game(shortcuts[0], set(), "D").cover_file, None)

# --- Console badge: system id from the launch options, never from the tags.
check("system id read from retro's launch options", lib.shortcut_system(shortcuts[0]), "atari2600")
check("no retro target, no system",
      [lib.shortcut_system({"launchoptions": x}) for x in ("", "-fullscreen", '"C:\\a b.exe"')],
      [None, None, None])
def logo_archive(names):
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for n in names:
            data = f"<svg {n}/>".encode()
            info = tarfile.TarInfo(f"system-logos-6344e4/system-logo-color/{n}.svg")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


with tempfile.TemporaryDirectory() as d:
    fetches = []
    badges = Badges(pathlib.Path(d), fetch=lambda: fetches.append(1) or logo_archive(["atari2600", "gc"]),
                    rasterise=lambda svg: b"PNG" + svg)
    tag = badges.tag("atari2600")
    check("badge tag = system + digest of logo and style",
          tag.startswith("atari2600-") and len(tag) == 18, True)
    check("ES-DE spelling used (gamecube -> gc)", badges.tag("gamecube") != "", True)
    check("one archive for every logo", len(fetches), 1)
    check("absent upstream: no badge, and not a failure", (badges.tag("pdp11"), badges.failed("pdp11")),
          ("", False))
    check("no system, no badge", (badges.tag(None), badges.failed(None)), ("", False))
    again = Badges(pathlib.Path(d), fetch=lambda: 1 / 0, rasterise=lambda s: 1 / 0)
    check("cached logo: no fetch, same tag", again.tag("atari2600"), tag)

    def down():
        raise __import__("requests").HTTPError("429 Too Many Requests")
    offline = Badges(pathlib.Path(d) / "empty", fetch=down)
    check("unreachable: no badge, and it IS a failure", (offline.tag("snes"), offline.failed("snes")),
          ("", True))
    from apollo_library_badges import RateLimited
    clock, asked = [1000.0], []

    def limited():
        asked.append(clock[0])
        raise RateLimited(600)
    gated = pathlib.Path(d) / "gated"
    first = Badges(gated, fetch=limited, now=lambda: clock[0])
    check("429: no badge, a failure, asked once",
          (first.tag("snes"), first.failed("snes"), len(asked)), ("", True, 1))
    clock[0] += 300
    still = Badges(gated, fetch=limited, now=lambda: clock[0])
    check("before Retry-After: gitlab.com is not asked again",
          (still.tag("snes"), len(asked), "next try" in still.failures.get("archive", "")), ("", 1, True))
    clock[0] += 301
    after = Badges(gated, fetch=lambda: logo_archive(["snes"]), rasterise=lambda svg: b"PNG" + svg,
                   now=lambda: clock[0])
    check("after Retry-After: fetched, gate cleared",
          (after.tag("snes") != "", (gated / "not-before").exists()), (True, False))
    badged = __import__("dataclasses").replace(g, badge=tag)
    check("the badge is in the cover's file name",
          lib.cover_path(badged), rf"{lib.COVERS_DIR}\shortcut-2933335047.{tag}.png")
    check("no badge, historical name kept", lib.cover_path(g), rf"{lib.COVERS_DIR}\shortcut-2933335047.png")
    job = plan.cover_jobs([badged], badges)[0]
    check("the covers job carries the logo PNG", base64.b64decode(job["badge"]), b"PNG<svg atari2600/>")
    inv = {"manifests": [], "users": [{"grid": ["2933335047p.png"], "grid_dir": "D:\\g",
           "shortcuts": base64.b64encode(blob).decode()}]}
    check("collect_games badges a shortcut that has a cover",
          plan.collect_games(inv, None, badges)[0].badge, tag)
    pending = plan.collect_games(inv, None, Badges(pathlib.Path(d) / "empty2", fetch=down))[0]
    check("logo failed to arrive: no cover drawn this pass", (pending.badge, pending.cover_file), ("", None))
    previous = json.dumps({"apps": [{"name": "x", "uuid": lib.app_uuid(pending), "image-path": "D:\\old.png"}]})
    entry = json.loads(plan.render([pending], {}, [], previous))["apps"][2]
    check("...and the entry keeps the cover it had", entry.get("image-path"), "D:\\old.png")
    inv["users"][0]["grid"] = []
    check("no cover, no badge (nothing to draw it on)", plan.collect_games(inv, None, badges)[0].badge, "")
check("BADGE_STYLE pinned (bump it with the drawing in the .ps1)", BADGE_STYLE, "3")

# --- Identities: pinned values. Changing either orphans every client shortcut.
fixed = json.loads(apollo.render_apps(apollo.ApolloParams()))["apps"]
check("namespace reproduces the fixed Desktop uuid",
      str(__import__("uuid").uuid5(lib.APPS_NAMESPACE, "Desktop")), fixed[0]["uuid"])
steam = lib.steam_game("2483190", "Forza Horizon 6", "https://x/cap.jpg")
check("steam uuid pinned", lib.app_uuid(lib.steam_game("1903340", "x", None)),
      "9cd75ab2-427f-5f53-a36d-6b4ab4620ebb")
check("steam uuid seeded by appid, not name", lib.app_uuid(steam),
      lib.app_uuid(lib.steam_game("2483190", "Renamed", None)))
entry = lib.app_entry(steam, True)
check("entry keeps the detached/cmd split", entry["detached"][0].endswith(
      "steam-launch.ps1 -Mode Game -Uri steam://rungameid/2483190"), True)
check("entry tracks game-session.ps1", lib.is_generated(entry), True)
prep = entry.get("prep-cmd") or [{}]
check("entry closes its game when Apollo terminates it",
      prep[0].get("undo", "").endswith(entry["cmd"].split("game-session.ps1 ", 1)[1] + " -Close"), True)
check("the close command has no do: Apollo would wait for it before launching",
      prep[0].get("do"), "")
check("fixed entries are not generated", [lib.is_generated(a) for a in fixed], [False, False])
check("no cover, no image-path", "image-path" in lib.app_entry(steam, False), False)

# --- Steam metadata: tool vs game, capsule URL, cache fallback.
info = {"status": "success", "data": {"228980": {"common": {"type": "Tool"}}}}
check("tool typed tool", meta_mod.parse_info("228980", info)["type"], "tool")
info = {"status": "success", "data": {"1": {"common": {"type": "Game", "library_assets_full": {
    "library_capsule": {"image": {"english": "h/c.jpg"}, "image2x": {"english": "h/c2.jpg"}}}}}}}
check("2x capsule preferred", meta_mod.parse_info("1", info)["cover"],
      "https://shared.steamstatic.com/store_item_assets/steam/apps/1/h/c2.jpg")
with tempfile.TemporaryDirectory() as d:
    calls = []

    def fetch(appid):
        calls.append(appid)
        if appid == "down":
            raise OSError("unreachable")
        return {"status": "success", "data": {appid: {"common": {"type": "Game"}}}}
    clock = [1000.0]
    cache = meta_mod.MetaCache(f"{d}/m.json", fetch=fetch, now=lambda: clock[0])
    cache.get("7")
    cache.get("7")
    check("cached answer reused", calls, ["7"])
    check("no answer at all -> None, reason kept", (cache.get("down"), "down" in cache.failures),
          (None, True))
    cache.save()
    clock[0] += meta_mod.CACHE_TTL_S + 1
    stale = meta_mod.MetaCache(f"{d}/m.json", fetch=lambda a: {"status": "error"},
                               now=lambda: clock[0])
    check("stale cache beats no answer", stale.get("7")["type"], "game")


# --- publish(): the whole pass, against fakes.
class FakeLib:
    def __init__(self, apps_json=None, inventory=None):
        self.apps_json = apps_json
        self.writes = []
        self.inv = inventory or {"manifests": [base64.b64encode(
            manifest(2483190, "Forza Horizon 6").encode()).decode()], "users": []}

    def reachable(self): return True
    def sync_scripts(self): return []
    def inventory(self): return self.inv
    def covers(self, jobs): return {j["dest"]: "made" for j in jobs}
    def read_apps(self): return self.apps_json
    def write_apps(self, text):
        self.writes.append(text)
        self.apps_json = text


class FakeApi:
    def __init__(self, running=""): self.running, self.reloads = running, 0
    def current_app(self): return self.running
    def reload_apps(self): self.reloads += 1


class Meta:
    failures = {}
    def get(self, appid): return {"type": "game", "cover": "https://c"}
    def save(self): pass


args = SimpleNamespace(dry_run=False, apollo_user="nivuus")
with tempfile.TemporaryDirectory() as d:
    state = sync.PendingReload(f"{d}/pending")
    run = lambda fl, api, st="running", a=args: sync.publish(  # noqa: E731
        a, domain_state=lambda: st, guest_lib=fl, meta=Meta(),
        api_factory=lambda gl, user: api, state=state)

    fl, api = FakeLib(), FakeApi()
    check("asleep guest: nothing", (run(fl, api, "shut off"), fl.writes), (0, []))
    dry = FakeLib()
    check("dry run writes nothing",
          (run(dry, api, a=SimpleNamespace(dry_run=True, apollo_user="n")), dry.writes), (0, []))
    owner = {"name": "Mine", "uuid": "u-1", "cmd": "notepad.exe"}
    fl = FakeLib(apps_json=json.dumps({"apps": [owner]}))
    check("idle: written then reloaded", (run(fl, api), len(fl.writes), api.reloads), (0, 1, 1))
    names = [a["name"] for a in json.loads(fl.writes[0])["apps"]]
    check("fixed, then games, then the owner's own entry",
          names, ["Desktop", "Steam Big Picture", "Forza Horizon 6", "Mine"])
    check("second pass: identical, nothing written", (run(fl, api), len(fl.writes)), (0, 1))
    busy = FakeApi(running="some-uuid")
    fl = FakeLib()
    check("session streaming: written, reload kept pending",
          (run(fl, busy), busy.reloads, state.get()), (0, 0, True))
    idle = FakeApi()
    check("pending reload retried on the next idle pass",
          (run(fl, idle), idle.reloads, state.get()), (0, 1, False))

    class Refusing(FakeApi):
        def current_app(self): raise ApolloError("login refused")
    check("Apollo refusal is an error, not silence", run(FakeLib(), Refusing()), 1)

# --- The guest scripts the entries call are shipped and provisioned.
assets = GUEST / "provision" / "assets"
provision = (GUEST / "provision" / "25-apollo.ps1").read_text(encoding="utf-8")
for name in GUEST_SCRIPTS:
    check(f"{name} is copied by 25-apollo.ps1", f"'{name}'" in provision, True)
# Windows PowerShell 5.1 reads a BOM-less script as ANSI: the new watcher
# carries no byte outside ASCII.
for script in (assets / "game-session.ps1", GUEST / "apollo-library-covers.ps1",
               GUEST / "apollo-library-inventory.ps1"):
    check(f"{script.name} is pure ASCII", script.read_bytes().isascii(), True)
session = (assets / "game-session.ps1").read_text(encoding="utf-8")
check("game-session.ps1 has a close mode", "[switch]$Close" in session and "Close-Game" in session, True)
check("game-session.ps1 closes the game Steam reports running",
      "[switch]$RunningSteamGame" in session and "RunningAppID" in session, True)
check("the running-game mode only closes, never watches",
      "if (-not $Close) { Write-Log '-RunningSteamGame is only meaningful with -Close'; return }" in session, True)
check("a game is asked to close before it is ended",
      0 <= session.find("CloseMainWindow()") < session.find("Stop-Process"), True)
check("close mode returns before watching", "if ($Close) { Close-Game; return }" in session, True)
launch = (assets / "steam-launch.ps1").read_text(encoding="utf-8")
check("steam-launch.ps1 knows Mode Game", "'Desktop', 'BigPicture', 'Game'" in launch, True)

if failures:
    print("\n".join(failures))
    sys.exit(1)
print("OK")
