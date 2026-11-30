"""What agent_sync.py wants C:\\nivuus\\agent to hold: the bundle.

Three parts, three owners, one place they meet:

  * agent.exe       - desk's binary, as desk publishes it (desk_agent.py);
  * run-agent.ps1   - the launcher, CODE from this repository
                      (provision/assets/run-agent.ps1);
  * agent-env.psd1  - the launcher's DATA: the platform's port and the
                      enrolment, rendered from desk's environment file
                      (agent_identity.py). It carries the enrolment secret.

The launcher and its data are managed only once desk has ENROLLED the agent.
Before that there is nothing to give it, and a launcher put there by
provisioning or by hand is left alone: delivering a port-only agent-env.psd1
over an enrolled guest would cut every session (run-agent.ps1 would start the
agent without identity). Without desk's environment file at all, the same.

Host-side only, standard library only.
"""
from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import agent_identity  # noqa: E402
import desk_agent  # noqa: E402

LAUNCHER = HERE / "provision" / "assets" / "run-agent.ps1"
LAUNCHER_NAME = LAUNCHER.name
IDENTITY_NAME = agent_identity.FILE_NAME

# What retention removes from C:\nivuus\agent: any "<part>.<suffix>" but the
# one rollback copy and the one rejected copy of each part. The same pattern
# is $StrayPattern in update-agent.ps1; test_console_agent_sync.py pins them.
STRAY_PATTERN = (r"^(agent\.exe|run-agent\.ps1|agent-env\.psd1)"
                 r"\.(?!(previous|rejected)$).+$")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Bundle:
    published: desk_agent.PublishedAgent
    identity: agent_identity.AgentIdentity | None
    launcher_sha256: str | None

    @property
    def manages_launcher(self) -> bool:
        return self.identity is not None

    @property
    def identity_sha256(self) -> str | None:
        return self.identity.sha256() if self.identity else None

    @property
    def key(self) -> str:
        """One digest for the three parts: what the state file records as
        delivered, or held. A change to any part is a new bundle."""
        return _sha256(":".join((self.published.sha256, self.launcher_sha256 or "-",
                                 self.identity_sha256 or "-")).encode())

    def differing(self, view) -> list[str]:
        """The parts the guest (a GuestView) does not hold as wanted."""
        parts = []
        if view.sha256 != self.published.sha256:
            parts.append("agent.exe")
        if self.manages_launcher:
            if view.launcher != self.launcher_sha256:
                parts.append(LAUNCHER_NAME)
            if view.identity != self.identity_sha256:
                parts.append(IDENTITY_NAME)
        return parts


class BundleError(RuntimeError):
    """desk's environment file cannot be turned into a launcher's data."""


def wanted(published: desk_agent.PublishedAgent) -> Bundle:
    try:
        identity = agent_identity.read_identity()
    except agent_identity.IdentityError as exc:
        raise BundleError(str(exc)) from exc
    if identity is None or not identity.enrolled:
        return Bundle(published=published, identity=None, launcher_sha256=None)
    return Bundle(published=published, identity=identity,
                  launcher_sha256=_sha256(LAUNCHER.read_bytes()))
