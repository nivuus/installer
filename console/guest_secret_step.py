"""The `secrets` step: the three 0600 files guest/build.py reads its secrets from.

Split out of guest_steps.py, which wires these into the step list.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

from guest_step import GuestBuildError

# The three secrets (SECRET_FILES, from console/guest_secrets.py), mapped to the file guest/build.py expects to read them from.
# build.py takes them as FILES and never on argv, so that they cannot leak
# into ps output or shell history; this step honours that by pointing
# --key-file & co. at files it wrote in mode 0600.


def secret_answer(answers: Mapping[str, object], key: str) -> str:
    value = answers.get(key)
    text = "" if value is None else str(value).strip()
    if not text:
        raise GuestBuildError(
            f"the answer '{key}' is empty; the guest cannot be built without "
            "it. Re-run the wizard and provide it.")
    return text


def secret_is_current(path: Path, expected: str) -> bool:
    """The file exists, is private, and holds exactly the answer given."""
    try:
        if not path.is_file():
            return False
        if path.stat().st_mode & 0o077:
            return False        # build.py refuses a group/world-readable secret
        return path.read_text().strip() == expected
    except OSError:
        return False


def write_secrets(secret_dir: Path, secret_paths: Mapping[str, Path],
                  secrets: Mapping[str, str]) -> None:
    secret_dir.mkdir(parents=True, exist_ok=True)
    secret_dir.chmod(0o700)
    for key, path in secret_paths.items():
        # os.open with an explicit mode, not write_text: the file must
        # never exist in 0644, not even for the instant before a chmod.
        # The mode argument only applies at CREATION, so an already
        # existing file still needs the fchmod below.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, (secrets[key] + "\n").encode("utf-8"))
        finally:
            os.close(fd)


def secrets_done(secret_paths: Mapping[str, Path],
                 secrets: Mapping[str, str]) -> bool:
    return all(secret_is_current(path, secrets[key])
               for key, path in secret_paths.items())
