"""What the desk agent in the guest needs to know about its platform.

`run-agent.ps1` (provision/assets) is CODE, the same for every console, and
lives in this repository. What differs per host - the platform's port and
the agent's enrolment - is DATA, rendered here into `agent-env.psd1` and laid
next to the launcher in `C:\\nivuus\\agent`, which reads it with
Import-PowerShellDataFile (data only, never executed).

Before 2026-11-30 the two were one file: the asset knew none of the
enrolment, so the production guest ran a launcher edited by hand (desk's
"lot 10B/10C", 2026-08-29: port 3445, AGENT_VM, AGENT_SECRET, SUPERVISEUR)
that no provisioning could reproduce, and a fresh guest got an agent with no
identity and the platform's old port 8080.

The single source is desk's own environment file. `desk`'s install hook
writes PLATEFORME_PORT there, and its activate hook appends AGENT_VM and
AGENT_SECRET once the agent is enrolled (desk `hooks/env_file.py`,
ACTIVATE_KEYS). Nothing is copied into this package: the file is read at the
point of use, by the build (fresh guests) and by agent_sync.py (provisioned
guests), the way desk_agent.py reads the published binary.

States:
  * no desk.env               - desk is not installed: None.
  * desk.env, no enrolment    - an identity with no AgentVm/AgentSecret; it
                                renders (the build needs the port), but
                                agent_sync never delivers it over an
                                enrolled one (see `enrolled`).
  * anything else unusable    - IdentityError (half an enrolment, no port,
                                a value that cannot be quoted).

Standard library only, like desk_agent.py.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

DESK_ENV = "/etc/nivuus/desk.env"
# Override for the test suites, never set in production.
DESK_ENV_ENV = "NIVUUS_DESK_ENV"

FILE_NAME = "agent-env.psd1"

# The host's address on the guest bridge, as the launcher always carried it.
# A host-specific constant documented with the others in console/README.md
# ("Limites connues"), not a desk setting: desk's PLATEFORME_HOTE is where
# desk LISTENS, which only coincides with this address on the reference host.
SIGNALING_HOST = "192.168.3.1"

_PORT_RE = re.compile(r"[1-9][0-9]{0,4}")
# What can sit between single quotes in a .psd1 without escaping.
_QUOTABLE_RE = re.compile(r"[\x21-\x26\x28-\x7e]+")


class IdentityError(RuntimeError):
    """desk's environment file cannot give the agent a usable identity."""


@dataclass(frozen=True)
class AgentIdentity:
    port: int
    vm: str | None
    secret: str | None

    @property
    def enrolled(self) -> bool:
        return bool(self.vm and self.secret)

    @property
    def signaling_url(self) -> str:
        return f"ws://{SIGNALING_HOST}:{self.port}"

    def render(self) -> str:
        """agent-env.psd1, byte for byte what the guest receives. Never
        printed: it carries the enrolment secret."""
        return ("# Rendered by the console package from desk's environment file.\n"
                "# Replaced by agent_sync.py; an edit here is lost.\n"
                "@{\n"
                f"    SignalingUrl = '{self.signaling_url}'\n"
                f"    AgentVm = '{self.vm or ''}'\n"
                f"    AgentSecret = '{self.secret or ''}'\n"
                "}\n")

    def sha256(self) -> str:
        return hashlib.sha256(self.render().encode("ascii")).hexdigest()


def env_path() -> Path:
    return Path(os.environ.get(DESK_ENV_ENV) or DESK_ENV)


def _read_env(path: Path) -> dict[str, str] | None:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise IdentityError(f"{path} is unreadable: {exc.strerror or exc}") from exc
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def read_identity(path: Path | None = None) -> AgentIdentity | None:
    """The agent's identity from desk's environment file, or None without desk.

    Error messages name keys, never values.
    """
    path = path or env_path()
    values = _read_env(path)
    if values is None:
        return None
    port = values.get("PLATEFORME_PORT", "")
    if not _PORT_RE.fullmatch(port) or int(port) > 65535:
        raise IdentityError(f"{path} carries no usable PLATEFORME_PORT")
    vm = values.get("AGENT_VM") or None
    secret = values.get("AGENT_SECRET") or None
    if bool(vm) != bool(secret):
        raise IdentityError(
            f"{path} carries {'AGENT_VM' if vm else 'AGENT_SECRET'} without "
            f"{'AGENT_SECRET' if vm else 'AGENT_VM'}: half an enrolment is "
            "never delivered")
    for key, value in (("AGENT_VM", vm), ("AGENT_SECRET", secret)):
        if value is not None and not _QUOTABLE_RE.fullmatch(value):
            raise IdentityError(f"{path}: {key} holds characters that cannot "
                                "be written into agent-env.psd1")
    return AgentIdentity(port=int(port), vm=vm, secret=secret)
