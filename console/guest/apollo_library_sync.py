#!/usr/bin/env python3
"""Publish every Steam game of the console as its own Moonlight entry.

Run by nivuus-guest-apollo-library.timer. A pass:
  1. the domain must be running; otherwise nothing (the guest is asleep).
  2. read the guest's Steam library (apollo-library-inventory.ps1): installed
     apps of every library folder, non-Steam shortcuts of every user.
  3. keep the apps Steam types "game" (apollo_library_meta.py) and every
     shortcut - the emulated games `retro sync` wrote there.
  4. make the missing covers (apollo-library-covers.ps1); an emulated game's
     carries its console's badge (apollo_library_badges.py).
  5. render apps.json: the two fixed entries, one entry per game, then any
     entry the owner added in Apollo's web UI, untouched. Written only when
     it differs from what the guest holds.
  6. make Apollo re-read it - only while NOTHING is streamed, because the one
     route that reloads also ends the running app. During a session, nothing
     is lost: Apollo re-reads apps.json by itself when that session ends.

A timer, not an event: games are installed from inside the guest and nothing
tells the host. A pass with nothing new writes nothing.

Exit status: 0 when the library is published or there was nothing to do;
1 when something needs a human (a refusal from Apollo, an unreadable file).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import apollo_library as lib  # noqa: E402
from apollo_library_plan import collect_games, cover_jobs, log, owner_entries, render  # noqa: E402
from apollo_library_guest import ApolloApi, ApolloError, GuestLibrary  # noqa: E402
from apollo_library_meta import MetaCache  # noqa: E402
from guest_secrets import secret_path  # noqa: E402
from retro_sync_guest import GuestError  # noqa: E402
import agent_sync_guest as host_virsh  # noqa: E402

APOLLO_URL = "https://192.168.3.2:47990"
STATE_DEFAULT = "/var/lib/nivuus/apollo-library/reload-pending"


class PendingReload:
    """A flag file: apps.json was written and Apollo has not re-read it yet."""

    def __init__(self, path: str = STATE_DEFAULT):
        self.path = Path(path)

    def get(self) -> bool:
        return self.path.exists()

    def set(self, pending: bool) -> None:
        if pending:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.touch()
        else:
            self.path.unlink(missing_ok=True)


def publish(args, domain_state=None, guest_lib=None, meta=None, api_factory=None,
            state=None) -> int:
    try:
        domstate = (domain_state or host_virsh.domain_state)()
    except host_virsh.SyncError as exc:
        log("error", str(exc))
        return 1
    if domstate != "running":
        return 0
    guest_lib = guest_lib or GuestLibrary()
    if not guest_lib.reachable():
        log("info", "deferred: the guest runs but WinRM does not answer yet")
        return 0
    meta = meta or MetaCache()
    try:
        if not args.dry_run:
            changed = guest_lib.sync_scripts()
            if changed:
                log("info", f"guest scripts updated: {', '.join(changed)}")
        games = collect_games(guest_lib.inventory(), meta)
        # A dry run makes no cover either, so it renders the entries without one.
        covers = {} if args.dry_run else guest_lib.covers(cover_jobs(games))
        for dest, outcome in covers.items():
            if outcome.startswith("error"):
                log("warning", f"cover {dest}: {outcome} - Apollo's default image meanwhile")
        current = guest_lib.read_apps()
        text = render(games, covers, owner_entries(current), current)
    except (GuestError, lib.LibraryError) as exc:
        log("error", str(exc))
        return 1
    finally:
        meta.save()
    if args.dry_run:
        same = "unchanged" if text == current else "would change"
        log("info", f"dry run: {len(games)} game(s), apps.json {same}")
        return 0
    state = state or PendingReload()
    if text != current:
        guest_lib.write_apps(text)
        state.set(True)
        log("info", f"apps.json written: {len(games)} game(s)")
    if not state.get():
        return 0
    return reload_when_idle(args, guest_lib, state, api_factory or _api)


def reload_when_idle(args, guest_lib, state, api_factory) -> int:
    """Reload Apollo's list once nothing streams; keep it pending until then.

    A pending reload survives this process: a pass that wrote apps.json but
    met a session, or a refusal, retries at the next pass instead of leaving
    the new games invisible until some session happens to end."""
    try:
        api = api_factory(guest_lib, args.apollo_user)
        running = api.current_app()
        if running:
            log("info", f"a session is streaming ({running}): reload deferred, and "
                        "Apollo also re-reads the list by itself when it ends")
            return 0
        api.reload_apps()
    except (ApolloError, GuestError) as exc:
        log("error", f"apps.json is written but Apollo was not reloaded: {exc}")
        return 1
    state.set(False)
    log("info", "Apollo reloaded its application list")
    return 0


def _api(guest_lib: GuestLibrary, user: str) -> ApolloApi:
    password = Path(secret_path("apollo_password")).read_text(encoding="utf-8").strip()
    return ApolloApi(APOLLO_URL, user, password, guest_lib.apollo_cert())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="compute, write nothing")
    ap.add_argument("--apollo-user", default="nivuus",
                    help="web manager user (console/wizard.yaml 'apollo_user')")
    return publish(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
