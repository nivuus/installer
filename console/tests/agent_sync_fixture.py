"""Shared harness of the agent_sync suites: a temporary desk publication,
desk.env and state file, and a fake host (libvirt, the guest, the share).

Importing it sets the NIVUUS_* overrides before agent_sync is imported."""
import argparse
import hashlib
import json
import os
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
CONSOLE = HERE.parent
sys.path.insert(0, str(CONSOLE / "guest"))
sys.path.insert(0, str(CONSOLE))

WORK = pathlib.Path(tempfile.mkdtemp(prefix="agent-sync-"))
os.environ["NIVUUS_DESK_AGENT_DIR"] = str(WORK / "desk-agent")
os.environ["NIVUUS_PACKAGES_DIR"] = str(WORK / "packages")
os.environ["NIVUUS_AGENT_SYNC_STATE"] = str(WORK / "state.json")
# Never the host's /run/nivuus: the suites run as an ordinary user, and a
# pass in progress on the machine running them must not defer theirs.
os.environ["NIVUUS_AGENT_SYNC_LOCK"] = str(WORK / "run" / "agent-sync.lock")
# No desk.env unless a suite writes one: the bundle is then the binary alone.
os.environ["NIVUUS_DESK_ENV"] = str(WORK / "desk.env")

# Re-exported to the suites, which must import them only after the overrides.
import agent_bundle  # noqa: E402,F401
import agent_sync  # noqa: E402,F401
import agent_sync_guest as guest  # noqa: E402
import desk_agent  # noqa: E402,F401


def publish(content: bytes, version="1.2.11"):
    directory = WORK / "desk-agent"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "agent.exe").write_bytes(content)
    manifest = {"schema": 1, "file": "agent.exe", "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "desk_version": version}
    (directory / "agent.manifest.json").write_text(json.dumps(manifest))
    return manifest["sha256"]


def desk_installed():
    pkg = WORK / "packages" / "desk"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "nivuus-package.yaml").write_text("name: desk\n")


OLD = hashlib.sha256(b"old agent").hexdigest()


class FakeHost:
    """The three seams, with a log of what touched the guest."""

    def __init__(self, state="running", dom_id="3", view=None, update=(0, "RESULT updated x"),
                 unreachable=False, update_raises=None):
        self.state, self.dom_id, self.view = state, dom_id, view
        self.update, self.unreachable = update, unreachable
        self.update_raises = update_raises
        self.calls = []

    def domain_state(self):
        self.calls.append("domstate")
        return self.state

    def domain_id(self):
        return self.dom_id

    def probe_guest(self):
        self.calls.append("probe")
        if self.unreachable:
            raise guest.GuestUnreachable("connection refused")
        return self.view

    def share_source(self):
        return WORK / "share"

    def stage(self, published, share, with_binary=True, bundle=None, parts=()):
        self.calls.append("stage" if with_binary else "stage-script")
        self.parts = list(parts)
        return guest.Staged(host_binary=share / "x", guest_script="G:\\s.ps1",
                            guest_binary="G:\\b.exe")

    def unstage(self, staged):
        self.calls.append("unstage")

    def run_update(self, staged, published, rollback=False, prune=False):
        self.calls.append("rollback" if rollback else "prune" if prune else "update")
        if self.update_raises:
            raise self.update_raises
        return self.update


def view(sha=OLD, running=True, streaming=None, share=True, launcher=None,
         identity=None, strays=()):
    return guest.GuestView(sha256=sha, running=running, streaming=streaming, share=share,
                           launcher=launcher, identity=identity, strays=strays)


def key_of(sha):
    """The bundle key of a binary-only bundle (no desk.env)."""
    return hashlib.sha256(f"{sha}:-:-".encode()).hexdigest()


def args(**kw):
    base = {"dry_run": False, "adopt": False, "retry": False, "reject": False}
    base.update(kw)
    return argparse.Namespace(**base)


def reset_state(content=None):
    path = WORK / "state.json"
    if content is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(json.dumps(content))


def state():
    return json.loads((WORK / "state.json").read_text())


