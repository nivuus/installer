#!/usr/bin/env python3
# policy: allow-fr-file - ruled 2026-09-05, reason below.
# This marker is the escape hatch the socle PROVIDES, and it requires a
# written reason: it is a named, dated exception, not the control being
# lowered. The real translation is tracked in docs/console-dettes.md
# under CI-3.
# 4 lines in main(): comments stating why the stale winget is pruned before
# the downloads and why its witness file is written last.

"""Build-time acquisition of the payload binaries that are not already local.

Networking is allowed HERE, and - with TWO named exceptions - nowhere else:
the guest provisions offline, so a URL that rots must break the build, never
an install. Nothing in this module is imported by the guest-facing code paths.

The first exception is retrogaming, and only when it is enabled: 32-retro.ps1
runs `retro install` on the guest, which downloads the emulators themselves.
They weigh about a gigabyte, they move on their own schedule, and freezing
them into the image would mean rebuilding it to refresh one - while that
install is idempotent and replayable. So this module still fetches,
offline-first, everything that install NEEDS (the interpreter, 7zr.exe, the
whole wheel closure), and the emulator archives it does not carry are pinned
by sha256 in the package's own manifest: a URL rotting there is a named
failure on the guest, recorded on the persistent volume, never a silent
substitution.

The second is Gaming Services (34-gaming-services.ps1), and it is not a
trade-off but a fact about the artefact: it is a Microsoft Store package, the
Store publishes no offline file, and its whole point is to be CURRENT - a
version frozen into the image is the "Ensure GamingServices is up to date"
error that stops a game launching, months later, on a console nobody wants to
reimage. The same arbitration as retrogaming applies to what CAN be frozen:
winget, the only client measured to reach the Store from a SKU that ships
none, travels offline and pinned (WINGET_VERSION, in winget_payload.py).

WHERE EACH PART LIVES. This module plans the downloads and runs them in
order (main), stages the desk agent and builds the retro wheelhouse; it
re-exports every name the callers and the suites reach through it:

  payload_fetch.py   fetch(): one download, its digest check, the TOFU manifest
  virtio_payload.py  the virtio-win ISO URL and the two drivers mined out of it
  winget_payload.py  the winget pin, its x64 frameworks and its version witness

Usage:
    sudo python3 fetch_payload.py --drivers-dir /media/data/nivuus-win-payload
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pinned_installers
# Re-exported: these lived here first, and smartmontools_sync.py and the
# suites still reach them through this module.
from payload_fetch import (BUILD_CACHE_DIRNAME, MANIFEST_NAME,  # noqa: F401
                           Download, FetchError, _check_manifest, fetch,
                           load_manifest)
from virtio_payload import (VIRTIO_ISO_URL, VIRTIO_MEMBERS,  # noqa: F401
                            extract_virtio, flatten_extracted)
from winget_payload import (WINGET_BASE_URL, WINGET_BUNDLE_NAME,  # noqa: F401
                            WINGET_DEPS_DIRNAME, WINGET_DEPS_MEMBER_DIR,
                            WINGET_DEPS_NAME, WINGET_DEPS_REQUIRED,
                            WINGET_DIRNAME, WINGET_LICENSE_NAME,
                            WINGET_STAMP_NAME, WINGET_VERSION,
                            extract_winget_deps, prune_stale_winget,
                            stamp_winget)

# console/ root, for desk_agent - the single definition of where desk
# publishes its agent, shared with build.py and guest_steps.py.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import desk_agent  # noqa: E402
import retro as retro_marker  # noqa: E402


STEAM_URL = "https://cdn.akamai.steamstatic.com/client/installer/SteamSetup.exe"
WINFSP_URL = ("https://github.com/winfsp/winfsp/releases/download/"
              "v2.0/winfsp-2.0.23075.msi")

# agent.exe is the ONE offline payload binary that is never downloaded, and
# this package does not own it: nivuus/desk builds it and publishes it in its
# own tree, next to a manifest carrying its sha256 (see console/desk_agent.py
# for the location, the format and the three states). install_desk_agent()
# stages what desk published, or stages nothing when desk is not installed.
AGENT_DIRNAME = "agent"

# Retrogaming (OPTIONAL, --retro). Three artefacts the guest cannot obtain on
# its own, ~30 MB in total: a payload built WITHOUT retrogaming carries none
# of them.
#
# 7zr.exe is a REQUIREMENT, not a convenience: RetroArch's archives - and
# only those, among the manifest's - use the BCJ2 compression filter, which
# py7zr marks "Unsupported" in its own code, and the vendor publishes no .zip
# variant. Without it, the emulator covering most of the retro library does
# not install at all.
SEVENZR_URL = "https://www.7-zip.org/a/7zr.exe"
# The guest ships no Python and the `retro` package is Python. This version
# is load-bearing beyond the interpreter itself: py7zr's dependencies are
# compiled wheels, tagged for one minor version, so the wheels downloaded
# below and the interpreter installed on the guest must agree. The wheel tag
# is DERIVED from this string at each use (py_tag) rather than written twice -
# the two drifting apart would produce wheels no guest Python can install, and
# pip would only say so at provisioning time, offline, on a screenless box.
RETRO_PYTHON_VERSION = "3.12.10"
RETRO_PYTHON_URL = (f"https://www.python.org/ftp/python/{RETRO_PYTHON_VERSION}"
                    f"/python-{RETRO_PYTHON_VERSION}-amd64.exe")
RETRO_DIRNAME = "retro"
RETRO_WHEELS_DIRNAME = "wheels"
# The retro wheel itself is NOT built here by default: it is the release
# pinned in pinned_installers.RETRO_WHEEL. --retro-src remains, as an
# explicit override, for a developer who wants a checkout on a test guest.


def py_tag(version: str = RETRO_PYTHON_VERSION) -> str:
    """The cpXY tag matching an x.y.z Python version: 3.12.10 -> "312".

    A function, called at each use, rather than a constant computed once at
    import: a constant frozen to today's literal ("312") happens to equal the
    derivation as long as the pinned version does not move, which is exactly
    the case where nobody notices it stopped deriving anything.
    """
    return "".join(version.split(".")[:2])


def prune_stale_retro(drivers_dir: Path) -> list[str]:
    """Drop Python installers pinned to a version this build no longer uses.

    drivers/ is a working tree that persists between builds, so a version
    bump would otherwise leave the OLD installer beside the new one - and the
    guest, taking the first by name, would install the OLD interpreter and
    then the NEW version's wheels. That breaks on the guest, loudly but very
    late. 32-retro.ps1 refuses the ambiguity; this removes it at the source.
    """
    retro_dir = drivers_dir / RETRO_DIRNAME
    wanted = f"python-{RETRO_PYTHON_VERSION}-amd64.exe"
    removed = []
    for stale in sorted(retro_dir.glob("python-*-amd64.exe")):
        if stale.name != wanted:
            stale.unlink()
            removed.append(stale.name)
    return removed


def resolve_retro(cli_value: bool | None, marker_path: str | None = None) -> bool:
    """Decide whether this fetch includes retrogaming.

    Same decision, same source and same precedence as build.py: an explicit
    --retro/--no-retro wins, otherwise the wizard's marker on this host
    decides. Fetching by a different rule than the build renders would be the
    one divergence that only shows up an hour into provisioning - a payload
    whose config/retro.psd1 says Enabled = $true with no drivers/retro/ in it.
    """
    if cli_value is not None:
        return cli_value
    # console/retro.py, the reader build.py re-exports: standard library
    # only, so this fetcher no longer has to import build.py (and jinja2).
    return retro_marker.read_retro_marker(marker_path)


def plan_downloads(drivers_dir: Path, retro: bool = False,
                   pinned_retro_wheel: bool = True) -> list[Download]:
    """Pure: what would be fetched, and where each file would land.

    The retro artefacts are appended ONLY when the operator asked for
    retrogaming: an installation without it has no reason to grow by an
    interpreter, an extractor and a wheelhouse it will never open.

    `pinned_retro_wheel` is False only for a --retro-src build, which makes
    its own wheel from a checkout: fetching the release beside it would only
    be removed again by build_retro_wheels().
    """
    winget_dir = drivers_dir / WINGET_DIRNAME
    items = [
        Download("steam", STEAM_URL, drivers_dir / "steam" / "SteamSetup.exe"),
        Download("winfsp", WINFSP_URL,
                 drivers_dir / "winfsp" / "winfsp-2.0.23075.msi"),
        # Pinned by version AND digest: see pinned_installers.py.
        *(Download(pin.name, pin.url,
                   drivers_dir / pin.subdir / pin.filename, pin.sha256)
          for pin in pinned_installers.PINNED),
        Download("virtio-iso", VIRTIO_ISO_URL,
                 drivers_dir / BUILD_CACHE_DIRNAME / "virtio-win.iso"),
        # winget is NOT behind a flag: the owner asked for Gaming Services by
        # default, and an appliance that silently lacks the only client able
        # to install it would fail at the one moment nobody is watching - the
        # first time a game asks for it.
        Download("winget-bundle", WINGET_BASE_URL + WINGET_BUNDLE_NAME,
                 winget_dir / WINGET_BUNDLE_NAME),
        # Renamed on landing: the source name carries a per-release hash, and
        # 33-winget.ps1 must point at ONE path that does not move with the
        # pin. The hash stays in WINGET_LICENSE_NAME, where a bump reads it.
        Download("winget-license", WINGET_BASE_URL + WINGET_LICENSE_NAME,
                 winget_dir / "License1.xml"),
        Download("winget-deps", WINGET_BASE_URL + WINGET_DEPS_NAME,
                 drivers_dir / BUILD_CACHE_DIRNAME / WINGET_DEPS_NAME),
    ]
    if retro:
        retro_dir = drivers_dir / RETRO_DIRNAME
        items += [
            Download("7zr", SEVENZR_URL, retro_dir / "7zr.exe"),
            Download("retro-python", RETRO_PYTHON_URL,
                     retro_dir / f"python-{RETRO_PYTHON_VERSION}-amd64.exe"),
        ]
        if pinned_retro_wheel:
            wheel = pinned_installers.RETRO_WHEEL
            items.append(Download(wheel.name, wheel.url,
                                  drivers_dir / wheel.subdir / wheel.filename,
                                  wheel.sha256))
    return items


def _replace_atomically(dest: Path, write) -> None:
    """Produce `dest` through a sibling temporary file and a rename."""
    part = dest.with_name(dest.name + ".part")
    try:
        write(part)
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)


def install_desk_agent(drivers_dir: Path):
    """Stage the agent desk published into the offline payload tree.

    Returns the PublishedAgent that was staged, or None when desk is not
    installed on this machine - in which case drivers/agent/ is REMOVED: the
    drivers directory is a persistent working tree, and an agent.exe left
    there by an earlier run would otherwise look like a current one.

    The source is verified against desk's manifest before anything is
    written, the copy is verified again once in place (a 20 MB file truncated
    by a full disk would otherwise surface deep inside provisioning, on a
    screenless guest), and the manifest is staged LAST: guest_steps.py reads
    "the staged manifest equals the published one" as "this payload carries
    the published agent", so it must never be there before the binary is.
    """
    try:
        published = desk_agent.published_agent()
        if published is not None:
            desk_agent.verify(published)
    except desk_agent.DeskAgentError as exc:
        raise FetchError(str(exc)) from exc
    dest_dir = drivers_dir / AGENT_DIRNAME
    if published is None:
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    staged_manifest = dest_dir / desk_agent.MANIFEST_NAME
    staged_manifest.unlink(missing_ok=True)
    dest = dest_dir / desk_agent.BINARY_NAME
    _replace_atomically(dest, lambda part: shutil.copyfile(published.binary, part))
    try:
        desk_agent.verify(published, dest)
    except desk_agent.DeskAgentError as exc:
        dest.unlink(missing_ok=True)
        raise FetchError(
            f"copying {published.binary} to {dest} did not produce the "
            f"published agent - the copy is corrupt, most likely truncated, "
            f"and was removed: {exc}") from exc
    _replace_atomically(staged_manifest,
                        lambda part: part.write_bytes(published.manifest_bytes))
    return published


def _pip(args: list[str], what: str) -> None:
    """Run pip on THIS host, and fail loudly with its own diagnostic."""
    proc = subprocess.run([sys.executable, "-m", "pip", *args],
                          text=True, capture_output=True)
    if proc.returncode != 0:
        raise FetchError(f"{what} failed (pip exited {proc.returncode}):\n"
                         f"{proc.stderr.strip()[-1200:]}")


def build_retro_wheels(retro_src: Path | None, drivers_dir: Path) -> Path:
    """Complete the `retro` wheelhouse with the wheel's WINDOWS dependencies.

    The wheel is the release pinned in pinned_installers.RETRO_WHEEL, which
    plan_downloads() fetched and checked against its digest - unless
    `retro_src` names a checkout, the explicit developer override, in which
    case it is built from there instead. Either way exactly ONE retro wheel
    is left: two versions side by side would leave "which one does the guest
    install?" to pip's ordering, and drivers/ persists between builds.

    The guest installs the package with `pip install --no-index`, so the
    whole dependency closure has to be here: provisioning must not depend on
    PyPI being reachable (the emulator downloads that follow are the one
    deliberate exception, and they are hash-pinned).

    --platform win_amd64 with --python-version is what makes this correct
    from a Linux build host: py7zr's dependencies (pycryptodomex, pyzstd,
    pybcj...) are COMPILED, and resolving them for the build host would
    quietly stage Linux .so wheels that no guest can install.
    """
    wheels = drivers_dir / RETRO_DIRNAME / RETRO_WHEELS_DIRNAME
    wheels.mkdir(parents=True, exist_ok=True)
    pinned = pinned_installers.RETRO_WHEEL.filename
    if retro_src is None:
        for stale in wheels.glob("retro-*.whl"):
            if stale.name != pinned:
                stale.unlink()
        wheel = wheels / pinned
        if not wheel.is_file():
            raise FetchError(
                f"the pinned retro wheel {pinned} is not in {wheels}: it is "
                "downloaded with the other --retro artefacts, so this run "
                "skipped or lost it")
    else:
        if not (retro_src / "pyproject.toml").is_file():
            raise FetchError(
                f"no retro package at {retro_src}: --retro-src must point at "
                "a nivuus/retro checkout (omit it to use the pinned release)")
        for stale in wheels.glob("retro-*.whl"):
            stale.unlink()
        _pip(["wheel", "--no-deps", "--wheel-dir", str(wheels), str(retro_src)],
             f"building the retro wheel from {retro_src}")
        built = list(wheels.glob("retro-*.whl"))
        if len(built) != 1:
            raise FetchError(f"expected exactly one retro wheel in {wheels}, "
                             f"got {[w.name for w in built]}")
        wheel = built[0]
    # --platform/--python-version are load-bearing, not decoration: without
    # them pip resolves for THIS host, and a Linux build machine would stage
    # manylinux .so wheels that no guest can install.
    tag = py_tag(RETRO_PYTHON_VERSION)
    _pip(["download", "--only-binary=:all:", "--platform", "win_amd64",
          "--python-version", tag, "--dest", str(wheels), str(wheel)],
         f"downloading the retro dependencies for cp{tag} win_amd64")
    return wheels


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fetch the B payload binaries")
    ap.add_argument("--drivers-dir", required=True)
    # Same switch, same default and same source as build.py --retro: None,
    # not False, so that omitting it means "do what the wizard recorded on
    # this host" and never "off" - fetching off a box whose owner DID check
    # the option would fail the build later, at build.py, with the payload
    # already claiming Enabled = $true.
    ap.add_argument(
        "--retro", action=argparse.BooleanOptionalAction, default=None,
        help="force fetching what retrogaming needs (7zr.exe, the Python "
             "installer and the retro wheelhouse, ~30 MB) on or off; without "
             "this flag, defaults to whatever the install wizard recorded on "
             "this host, exactly like build.py")
    ap.add_argument("--retro-src", default=None,
                    help="build the retro wheel from this nivuus/retro "
                         "checkout instead of using the pinned release "
                         f"(v{pinned_installers.RETRO_VERSION}); a developer "
                         "override, never passed by activate")
    args = ap.parse_args(argv)
    drivers = Path(args.drivers_dir)
    retro_src = Path(args.retro_src) if args.retro_src else None
    try:
        retro = resolve_retro(args.retro)
        print("retrogaming: " + ("enabled" if retro else "disabled") + (
            " (--retro/--no-retro given explicitly)" if args.retro is not None
            else " (from the install wizard's marker, no --retro/--no-retro "
                 "given)"))
        agent = install_desk_agent(drivers)
        if agent is None:
            print(f"  agent: SKIPPED - the desk package is not installed "
                  f"(nothing published under {desk_agent.agent_dir()}). The "
                  "guest is built without the desk agent; stage 40 will say "
                  "so on the guest.")
        else:
            print(f"  agent sha256 {agent.sha256} (published by desk "
                  f"{agent.desk_version} in {agent.binary.parent}, verified "
                  "against its manifest)")
        # AVANT les telechargements : fetch() garde ce qui existe deja, donc
        # un epinglage releve ne change rien tant que l ancien est encore la.
        for gone in prune_stale_winget(drivers):
            print(f"  winget: removed the stale {gone}")
        for gone in pinned_installers.prune_stale(drivers):
            print(f"  removed the stale installer {gone}")
        for item in plan_downloads(drivers, retro=retro,
                                   pinned_retro_wheel=retro_src is None):
            print(f"  {item.name} sha256 {fetch(item, drivers)}")
        extract_virtio(drivers / BUILD_CACHE_DIRNAME / "virtio-win.iso", drivers)
        extract_winget_deps(
            drivers / BUILD_CACHE_DIRNAME / WINGET_DEPS_NAME, drivers)
        # Le temoin en dernier : une extraction interrompue ne doit pas laisser
        # croire que cet epinglage est completement pose.
        stamp_winget(drivers)
        if retro:
            for gone in prune_stale_retro(drivers):
                print(f"  retro: removed the stale {gone}")
            wheels = build_retro_wheels(retro_src, drivers)
            names = sorted(w.name for w in wheels.glob("*.whl"))
            print(f"  retro: {len(names)} wheels in {wheels}")
            print("    " + ", ".join(names))
    except FetchError as exc:
        raise SystemExit(str(exc))
    if not retro:
        print("\nRetrogaming is off for this payload: 7zr.exe, the Python "
              "installer and the retro wheels were NOT fetched, and "
              "32-retro.ps1 will say on the guest that the option is off.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
