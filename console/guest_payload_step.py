"""The `payload` step's predicate: is the offline payload staged for THIS build?

Split out of guest_steps.py, which wires it into the step list next to the
fetch_payload.py command it guards.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Mapping

import desk_agent
from retro import read_retro_marker

HERE = Path(__file__).resolve().parent
GUEST_DIR = HERE / "guest"

# Where fetch_payload.py stages the desk agent inside the payload tree.
# Mirrors that script's AGENT_DIRNAME - copied, not imported (guest_steps.py's
# module docstring's rule). See agent_staged() for what "staged" means.
PAYLOAD_AGENT_DIR = Path("agent")


def _guest_module(name: str):
    """Import a module of guest/ that needs nothing but the standard library.

    Lazily and on its own: the other guest/ modules import jinja2 at module
    scope, and this one must stay importable on a target that has none
    (same convention as guest_disk.sysfs_size).
    """
    if str(GUEST_DIR) not in sys.path:
        sys.path.insert(0, str(GUEST_DIR))
    return __import__(name)


def payload_witnesses(retro: bool = False) -> list[Path]:
    """The pinned artefacts, at their pinned names.

    Their presence proves the CURRENT fetch_payload.py ran, not merely that
    some payload/ tree exists: a tree staged before they were downloads, or
    before a pin bump, does not carry these names. With retro on, the
    pinned retro wheel joins them - payload.RETRO_BINARIES only asks for
    "a retro-*.whl", which a wheel of the previous release satisfies. The
    desk agent is NOT a witness - a console without desk has none - and is
    judged on its own by agent_staged().
    """
    pins = _guest_module("pinned_installers")
    chosen = list(pins.PINNED) + ([pins.RETRO_WHEEL] if retro else [])
    return [Path(pin.subdir) / pin.filename for pin in chosen]


def retro_wanted(answers: Mapping[str, object],
                 marker_path: str | None = None) -> bool:
    """Is retrogaming part of THIS build? The decision fetch and build make.

    fetch_payload.py and build.py both receive --retro/--no-retro from
    guest_steps._retro_flag() when the answer exists, and fall back to the
    wizard's marker when it does not. The predicate must ask the same
    question, or it judges a payload against a build that will not happen.
    The answer's type is validated by _retro_flag() before this runs.
    """
    if "retro" in answers:
        return answers["retro"] is True
    return read_retro_marker(marker_path)


def agent_staged(payload_dir: Path,
                 published: Callable[[], object] | None = None) -> bool:
    """Does the payload tree carry exactly the agent desk published NOW?

    This is what makes the two packages converge whatever the order of their
    updates: the agent is compared with desk's publication every time the
    `payload` step is asked whether it is done, so a desk update that
    republished the agent makes the step replay, and nothing kept inside the
    console package can go stale.

      * desk not installed  - staged means "no agent/ directory at all": one
        left by an earlier run must be removed by fetch_payload.py.
      * an agent published  - staged means agent.exe is there and the staged
        manifest equals the published one byte for byte. fetch_payload.py
        writes that manifest last, after verifying the copy, so its presence
        vouches for the binary beside it.
      * anything unusable (desk installed but nothing published, unreadable
        manifest) - not staged: the step runs, and fetch_payload.py refuses
        with the sentence that says what to do.
    """
    try:
        agent = (published or desk_agent.published_agent)()
    except desk_agent.DeskAgentError:
        return False
    staged_dir = payload_dir / PAYLOAD_AGENT_DIR
    if agent is None:
        return not staged_dir.exists()
    try:
        staged = (staged_dir / desk_agent.MANIFEST_NAME).read_bytes()
    except OSError:
        return False
    return (staged == agent.manifest_bytes
            and (staged_dir / desk_agent.BINARY_NAME).is_file())


def payload_done(payload_dir: Path,
                 published_agent: Callable[[], object] | None = None,
                 retro: bool = False) -> bool:
    """Does the payload carry what build.py will require of it?

    fetch_payload.py is offline-first and cheap to replay, so this does not
    re-verify digests - fetch() does that far better. But it asks EXACTLY
    the question build.py's completeness check asks, through the same
    function (payload.missing_binaries) and the same retro decision: a
    predicate asking less is a step reporting "done" in front of a build
    that then refuses with "offline payload incomplete" and nothing left to
    fetch the gap. Measured 2026-11-30 on the reference host: a payload
    staged with retro off, the answer switched to retro on, `payload: deja
    fait`, and build.py refused on 7zr.exe and the Python installer.

    Two things are asked on top of build.py's list:

    The pinned artefacts, by their PINNED file names (payload_witnesses):
    build.py's globs accept an installer of any version, so a pin bump
    would otherwise leave the step done on the previous version.

    The desk agent, against what desk published at THIS moment - see
    agent_staged(). It is judged there rather than through build.py's
    AGENT_BINARIES (hence agent=False below), because "an agent.exe is
    present" is weaker than "the agent desk publishes now is staged".
    """
    if not agent_staged(payload_dir, published_agent):
        return False
    if not all((payload_dir / rel).is_file()
               for rel in payload_witnesses(retro)):
        return False
    payload = _guest_module("payload")
    return not payload.missing_binaries(payload_dir, retro=retro, agent=False)
