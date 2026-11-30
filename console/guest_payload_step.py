"""The `payload` step's predicate: is the offline payload staged for THIS build?

Split out of guest_steps.py, which wires it into the step list next to the
fetch_payload.py command it guards.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

import desk_agent

HERE = Path(__file__).resolve().parent
GUEST_DIR = HERE / "guest"

# Where fetch_payload.py stages the desk agent inside the payload tree.
# Mirrors that script's AGENT_DIRNAME - copied, not imported (guest_steps.py's
# module docstring's rule). See agent_staged() for what "staged" means.
PAYLOAD_AGENT_DIR = Path("agent")


def payload_witnesses() -> list[Path]:
    """The pinned installers, at their pinned names.

    Their presence proves the CURRENT fetch_payload.py ran, not merely that
    some payload/ tree exists: a tree staged before they were downloads, or
    before a pin bump, does not carry these names. The desk agent is NOT a
    witness any more - a console without desk has none - and is judged on
    its own by agent_staged().

    guest/pinned_installers.py is imported lazily and on its own: the other
    guest/ modules import jinja2 at module scope, and this one must stay
    importable on a target that has none (same convention as
    guest_disk.sysfs_size).
    """
    if str(GUEST_DIR) not in sys.path:
        sys.path.insert(0, str(GUEST_DIR))
    import pinned_installers  # noqa: PLC0415

    return [Path(pin.subdir) / pin.filename for pin in pinned_installers.PINNED]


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
                 published_agent: Callable[[], object] | None = None) -> bool:
    # Shallow on purpose: fetch_payload.py is offline-first and cheap to
    # replay, so it re-verifies what is there far better than we could.
    #
    # But shallow is not "anything at all". Two things are named:
    #
    # The pinned NVIDIA and Apollo installers, by their PINNED file
    # names: a payload staged before they were fetched carries neither
    # (measured on the reference host 2026-10-08), and a pin bump leaves
    # the old version's name. Either way the step must replay, or
    # build.py stops at "offline payload incomplete" with nothing left
    # to fetch them.
    #
    # The desk agent, against what desk published at THIS moment - see
    # agent_staged(). It used to be a file inside this package, and the
    # witness of this predicate; it is now desk's, read where desk
    # publishes it, so a payload carrying an older agent (or one left
    # from before desk was removed) is not done.
    if not agent_staged(payload_dir, published_agent):
        return False
    return all((payload_dir / rel).is_file() for rel in payload_witnesses())
