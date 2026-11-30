"""The guest image's fingerprint, the stamp that records it, and its inputs.

Split out of guest_steps.py. The `build` step (guest_build_step.py) skips only
when the stamp next to the ISO positively matches the fingerprint of what
would enter the image now; every read error means "rebuild".
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Mapping

from guest_build_inputs import (BUILD_INPUT_DIRS, BUILD_INPUT_EXCLUDED,
                                BUILD_INPUT_FILES)
from guest_secrets import SECRET_FILES

HERE = Path(__file__).resolve().parent
GUEST_DIR = HERE / "guest"

# Bumped whenever the meaning of the fingerprint changes, so that stamps
# written by an older version read as "rebuild" rather than as a match.
FINGERPRINT_VERSION = 1


def _secret_digest(key: str, value: object) -> str:
    """Irreversible stand-in for a secret, for the fingerprint material.

    The fingerprint file sits next to the ISO. Putting a password in it in
    clear would undo the care taken to keep secrets off argv, so what enters
    the material is a digest, domain-separated by the answer's own name so
    two answers holding the same string still read as different inputs.
    """
    return hashlib.sha256(f"{key}\x00{value}".encode("utf-8")).hexdigest()


def build_fingerprint(iso: str, payload_files: Mapping[str, str],
                      answers: Mapping[str, object], data_gib: int,
                      build_inputs: Mapping[str, str] | None = None) -> str:
    """Identity of what ENTERS the image, as a hex digest.

    Dates are deliberately not part of it: the payload gets touched without
    the ISO needing a rebuild, and the reverse happens too. What counts is
    the source medium's identity, the payload tree, the answers that shape
    the image, the partition size derived from the disk, and the package's
    own build inputs.

    THE SECRETS COUNT TOO, and that is not obvious: each of the three is
    baked into the image (the product key and the administrator password
    into the answer file, the Apollo password into secrets.psd1). Leaving
    them out let `secrets` report "not done" while `build` reported "done",
    so a changed administrator password shipped an ISO still carrying the
    old one - exactly the failure this mechanism exists to prevent. They
    enter as digests, never in clear: see _secret_digest.

    `build_inputs` is the package's own code and data that shape the image -
    build.py, the answer-file template, provision/, assets/. Without it, a
    package upgrade would happily reuse an ISO built by the previous
    version. It is a parameter rather than a read, so this function stays
    pure; guest_steps.plan_steps always supplies it (see package_inputs).
    """
    material = {
        "version": FINGERPRINT_VERSION,
        "iso": iso,
        "payload": {name: payload_files[name] for name in sorted(payload_files)},
        "answers": {key: answers[key] for key in sorted(answers)
                    if key not in SECRET_FILES},
        "secrets": {key: _secret_digest(key, answers[key])
                    for key in sorted(SECRET_FILES) if key in answers},
        "inputs": {name: build_inputs[name] for name in sorted(build_inputs or {})},
        "data_gib": data_gib,
    }
    blob = json.dumps(material, sort_keys=True, default=repr, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def build_stamp_path(iso_path: str) -> str:
    """Where the fingerprint lives: right next to the ISO it describes."""
    return f"{iso_path}.fingerprint"


def write_build_stamp(stamp_path: str, fingerprint: str) -> None:
    """Record a fingerprint. Only ever called after a build SUCCEEDS."""
    path = Path(stamp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": FINGERPRINT_VERSION,
                                "fingerprint": fingerprint}) + "\n")


def build_is_current(stamp_path: str, expected: str) -> bool:
    """True only when the stamp positively says the ISO matches `expected`.

    FALSE on every error: absent, unreadable, not JSON, JSON of the wrong
    shape, no fingerprint field, a fingerprint that is not a string. All of
    them mean "we do not know", and not knowing means rebuild.
    """
    try:
        data = json.loads(Path(stamp_path).read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    recorded = data.get("fingerprint")
    if not isinstance(recorded, str):
        return False
    return recorded == expected


def payload_tree(directory: str) -> dict[str, str]:
    """Map every payload file to the sha256 of its content.

    Content, not size or mtime: fetch_payload.py replaces a binary in place
    when a pinned URL moves, and a same-sized replacement must still count as
    a different image.
    """
    root = Path(directory)
    tree: dict[str, str] = {}
    if not root.is_dir():
        return tree
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        tree[path.relative_to(root).as_posix()] = digest.hexdigest()
    return tree


def package_inputs(guest_dir: str | Path = GUEST_DIR,
                   console_dir: str | Path = HERE) -> dict[str, str]:
    """Hash the package files that shape the image. Missing ones are recorded.

    A missing input is a sentinel, not an exception: the build will fail on
    it anyway with a better message, and a predicate that raises here would
    have to be caught somewhere to mean "rebuild" - simpler to let the
    fingerprint change.
    """
    guest = Path(guest_dir)
    inputs: dict[str, str] = {}
    for name in BUILD_INPUT_FILES:
        inputs[f"guest/{name}"] = _file_digest(guest / name)
    for name in BUILD_INPUT_DIRS:
        for key, digest in payload_tree(str(guest / name)).items():
            inputs[f"guest/{name}/{key}"] = digest
    # build.py imports it for the retro marker path, and a change there moves
    # where the retrogaming choice is read from.
    inputs["retro.py"] = _file_digest(Path(console_dir) / "retro.py")
    # build.py and fetch_payload.py import it to find and check the desk
    # agent: a change there moves what is accepted into the image.
    inputs["desk_agent.py"] = _file_digest(Path(console_dir) / "desk_agent.py")
    return inputs


def undeclared_guest_modules(guest_dir: str | Path = GUEST_DIR) -> list[str]:
    """Modules under guest/ that are in neither the inputs nor the exclusions.

    BUILD_INPUT_FILES is an explicit list, and an explicit list is exactly
    what someone adding a module forgets to extend. The omission is invisible
    - nothing errors, the ISO simply keeps its old fingerprint and a package
    upgrade reuses an image built from the previous code. This repository has
    already paid that failure once, on a placement table.

    So every `.py` directly under guest/ must be classified, one way or the
    other, and the caller reports the ones that are not BY NAME: the person
    reading that message six months from now has just added a file and needs
    to be told which one, not that "something" is missing.
    """
    guest = Path(guest_dir)
    if not guest.is_dir():
        return []
    known = set(BUILD_INPUT_FILES) | set(BUILD_INPUT_EXCLUDED)
    return sorted(p.name for p in guest.glob("*.py") if p.name not in known)


def _file_digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "missing"
