"""What agent_sync.py needs to touch: libvirt, the Console share, the guest.

Kept apart from the decision logic so that logic can be driven, in the
tests, by fakes of exactly these three seams (`Host` below), while the
production path runs the real commands. Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import agent_bundle  # noqa: E402
import desk_agent  # noqa: E402
from guest_secrets import ADMIN_PASSWORD_FILE  # noqa: E402
from retro_sync import SESSION_SCRIPT  # noqa: E402

VM_NAME = "Windows"
WINRM_EXEC = HERE / "winrm_exec.py"
GUEST_SCRIPT = HERE / "update-agent.ps1"

# The share 35-shares.ps1 mounts on G:, declared in domain.py's SHARES
# (tag "Console", letter "G"; test_console_agent_sync.py pins both against
# that table). The HOST side of it is read from the live domain, never
# assumed: see console_share_source().
SHARE_TAG = "Console"
SHARE_LETTER = "G"
# A root-only dot-directory, like the .deploy-retro one already on that
# share: the guest reads it through virtiofsd (root), nobody on the LAN does.
STAGING_DIR = ".nivuus-agent"
STAGING_MODE = 0o750

# The agent as provision/40-agent.ps1 lays it down.
GUEST_AGENT_DIR = r"C:\nivuus\agent"
GUEST_AGENT_EXE = GUEST_AGENT_DIR + r"\agent.exe"

# winrm_exec.py's own exit codes for a failure of the client itself.
EXIT_UNREACHABLE = 69
EXIT_PROTOCOL = 76
EXIT_AUTH = 77

PROBE_TIMEOUT_S = 120
# update-agent.ps1 waits at most 30 s to stop, 90 s to start and 60 s of
# stability, twice when it rolls back, plus a 14 MB copy. A ceiling for a
# guest that is stuck, not an estimate.
UPDATE_TIMEOUT_S = 900

_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}")


class GuestUnreachable(RuntimeError):
    """WinRM could not reach the guest: it is booting, resuming, or gone."""


class SyncError(RuntimeError):
    """Something that must be fixed by someone, named."""


@dataclass(frozen=True)
class GuestView:
    sha256: str | None      # of C:\nivuus\agent\agent.exe, None when absent
    running: bool           # an agent.exe runs from that path
    streaming: str | None   # the Moonlight session in progress, if any
    share: bool             # the Console share is mounted
    launcher: str | None = None   # sha256 of run-agent.ps1, None when absent
    identity: str | None = None   # sha256 of agent-env.psd1, None when absent
    strays: tuple = ()      # files retention would remove (names only)


def _run(argv, timeout=60):
    """Run a host command (virsh). A command that cannot be started at all
    (not installed, not executable) or that hangs is a SyncError naming the
    command and the cause, which every CLI built on this module logs and
    exits on, rather than a traceback a journal reader has to decode."""
    env = {**os.environ, "LC_ALL": "C"}
    command = " ".join(argv)
    try:
        return subprocess.run(argv, capture_output=True, text=True, env=env,
                              timeout=timeout)
    except FileNotFoundError:
        raise SyncError(f"{command} failed: {argv[0]} is not installed on this "
                        "host (not found on PATH)") from None
    except OSError as exc:
        raise SyncError(f"{command} failed: {argv[0]} cannot be run "
                        f"({exc.strerror or exc})") from None
    except subprocess.TimeoutExpired:
        raise SyncError(f"{command} did not answer within {timeout:g} s") from None


def domain_state() -> str:
    proc = _run(["virsh", "domstate", VM_NAME])
    if proc.returncode != 0 or not proc.stdout.strip():
        raise SyncError(f"virsh domstate {VM_NAME} failed: "
                        f"{(proc.stderr or proc.stdout).strip() or proc.returncode}")
    return proc.stdout.strip().splitlines()[0]


def domain_id() -> str:
    """libvirt's id of the running domain: a new one at every start,
    including every resume from hibernation (the domain is shut off in
    between). It is what tells "the same boot of the guest" apart."""
    proc = _run(["virsh", "domid", VM_NAME])
    value = proc.stdout.strip()
    if proc.returncode != 0 or not value.isdigit():
        raise SyncError(f"virsh domid {VM_NAME} failed: "
                        f"{(proc.stderr or proc.stdout).strip() or proc.returncode}")
    return value


def console_share_source(domain_xml: str) -> Path:
    """The host directory behind the Console share, from the domain XML."""
    root = ElementTree.fromstring(domain_xml)
    for fs in root.iter("filesystem"):
        target = fs.find("target")
        source = fs.find("source")
        if target is not None and target.get("dir") == SHARE_TAG and source is not None:
            return Path(source.get("dir"))
    raise SyncError(f"the {VM_NAME} domain carries no virtiofs share tagged "
                    f"{SHARE_TAG!r}: there is no channel to hand the agent to "
                    "the guest")


def live_share_source() -> Path:
    proc = _run(["virsh", "dumpxml", VM_NAME])
    if proc.returncode != 0:
        raise SyncError(f"virsh dumpxml {VM_NAME} failed: {proc.stderr.strip()}")
    return console_share_source(proc.stdout)


def winrm(kind: str, command: str, timeout: float):
    """(exit code, stdout, stderr) of one command in the guest.

    The client's own failures are told apart by their exit code (see
    winrm_exec.py): unreachable raises GuestUnreachable, a refused password
    or a protocol error raises SyncError. Anything else is the command's.
    """
    env = {**os.environ, "LC_ALL": "C"}
    env.setdefault("GUEST_PASS_FILE", ADMIN_PASSWORD_FILE)
    try:
        proc = subprocess.run([sys.executable, str(WINRM_EXEC), kind, command],
                              capture_output=True, text=True, env=env,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SyncError(f"the guest did not answer within {timeout:g} s; "
                        "the outcome in the guest is unknown and the next "
                        "pass will read it") from None
    if proc.returncode == EXIT_UNREACHABLE:
        raise GuestUnreachable(proc.stderr.strip())
    if proc.returncode in (EXIT_AUTH, EXIT_PROTOCOL):
        raise SyncError(proc.stderr.strip())
    return proc.returncode, proc.stdout, proc.stderr


PROBE_PS = (
    "$ErrorActionPreference = 'Stop'; $exe = '" + GUEST_AGENT_EXE + "'; "
    "$sha = $null; if (Test-Path $exe) { "
    "$sha = (Get-FileHash -Algorithm SHA256 -Path $exe).Hash.ToLowerInvariant() }; "
    "$run = @(Get-CimInstance -ClassName Win32_Process -Filter \"Name = 'agent.exe'\" | "
    "Where-Object { $_.ExecutablePath -eq $exe }).Count -gt 0; "
    "$s = @(Get-CimInstance -ClassName Win32_Process -Filter \"Name = 'powershell.exe'\" | "
    "Where-Object { $_.CommandLine -like '*" + SESSION_SCRIPT + "*' }); "
    "$stream = $null; if ($s.Count -gt 0) { $stream = (($s | ForEach-Object "
    "{ \"PID $($_.ProcessId)\" }) -join ', ') }; "
    # Honest for the update: Test-Path here runs in the same WinRM network
    # logon, and the same PowerShell, as update-agent.ps1 reading the staged
    # files from that letter; the drive letters of the share services
    # (LocalSystem) are global, so no logon sees a letter another does not.
    "$share = Test-Path '" + SHARE_LETTER + ":\\'; "
    # Digests and names only: agent-env.psd1 carries the enrolment secret,
    # and every line of guest output ends up in the journal.
    "$dir = '" + GUEST_AGENT_DIR + "'; "
    "$h = @{}; foreach ($n in '" + agent_bundle.LAUNCHER_NAME + "','"
    + agent_bundle.IDENTITY_NAME + "') { $p = Join-Path $dir $n; $h[$n] = $null; "
    "if (Test-Path $p) { $h[$n] = (Get-FileHash -Algorithm SHA256 -Path $p)"
    ".Hash.ToLowerInvariant() } }; "
    "$strays = @(Get-ChildItem -LiteralPath $dir -File -ErrorAction SilentlyContinue | "
    "Where-Object { $_.Name -match '" + agent_bundle.STRAY_PATTERN + "' } | "
    "ForEach-Object { $_.Name }); "
    "[Console]::Out.Write((@{sha256 = $sha; running = $run; streaming = $stream; "
    "share = $share; launcher = $h['" + agent_bundle.LAUNCHER_NAME + "']; "
    "identity = $h['" + agent_bundle.IDENTITY_NAME + "']; strays = $strays} "
    "| ConvertTo-Json -Compress))"
)


def parse_probe(stdout: str) -> GuestView:
    try:
        data = json.loads(stdout.strip())
        strays = data.get("strays") or ()
        # Windows PowerShell 5.1 may serialise a one-element array as its item.
        strays = (strays,) if isinstance(strays, str) else tuple(strays)
        return GuestView(sha256=data["sha256"], running=bool(data["running"]),
                         streaming=data["streaming"] or None,
                         share=bool(data["share"]),
                         launcher=data.get("launcher") or None,
                         identity=data.get("identity") or None,
                         strays=tuple(sorted(str(n) for n in strays)))
    except (ValueError, KeyError, TypeError) as exc:
        raise SyncError(f"unreadable guest probe answer {stdout.strip()!r}: {exc}") from exc


def probe_guest() -> GuestView:
    code, out, err = winrm("ps", PROBE_PS, PROBE_TIMEOUT_S)
    if code != 0:
        raise SyncError(f"the guest probe failed (exit {code}): {(err or out).strip()}")
    return parse_probe(out)


def _place(source: Path, dest: Path) -> None:
    """Copy to a temporary name in the same directory, then rename."""
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-")
    os.close(fd)
    try:
        shutil.copyfile(source, tmp)
        os.chmod(tmp, 0o640)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@dataclass(frozen=True)
class Staged:
    host_binary: Path
    guest_script: str
    guest_binary: str
    # The launcher and its data, when this pass delivers them:
    # (host path, guest path, sha256), or None.
    launcher: tuple | None = None
    identity: tuple | None = None


def _write_secret(dest: Path, content: str) -> None:
    """agent-env.psd1 onto the share: created 0600 under a temporary name
    (never readable by anyone else, not even for an instant), then renamed."""
    tmp = dest.with_name(f".tmp-{dest.name}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, content.encode("ascii"))
    finally:
        os.close(fd)
    os.replace(tmp, dest)


def stage(published: desk_agent.PublishedAgent, share: Path,
          with_binary: bool = True, bundle=None, parts=()) -> Staged:
    """Put update-agent.ps1 on the Console share, with the binary (not for a
    rollback or a prune) and, for each name in `parts`, the launcher or its
    data from `bundle`.

    The staged copy is verified against the manifest here too, so a full
    disk or a torn copy is caught on the host rather than refused by the
    guest after a 14 MB transfer.
    """
    if not share.is_dir():
        raise SyncError(f"the Console share's host directory {share} does not exist")
    directory = share / STAGING_DIR
    directory.mkdir(mode=STAGING_MODE, exist_ok=True)
    os.chmod(directory, STAGING_MODE)
    for leftover in directory.glob(".tmp-*"):
        leftover.unlink()
    name = f"agent-{published.sha256}.exe"
    binary = directory / name
    if with_binary:
        _place(published.binary, binary)
        desk_agent.verify(published, binary)
    _place(GUEST_SCRIPT, directory / GUEST_SCRIPT.name)
    prefix = f"{SHARE_LETTER}:\\{STAGING_DIR}\\"
    launcher = identity = None
    if agent_bundle.LAUNCHER_NAME in parts:
        dest = directory / agent_bundle.LAUNCHER_NAME
        _place(agent_bundle.LAUNCHER, dest)
        launcher = (dest, prefix + dest.name, bundle.launcher_sha256)
    if agent_bundle.IDENTITY_NAME in parts:
        dest = directory / agent_bundle.IDENTITY_NAME
        _write_secret(dest, bundle.identity.render())
        identity = (dest, prefix + dest.name, bundle.identity_sha256)
    return Staged(host_binary=binary, guest_script=prefix + GUEST_SCRIPT.name,
                  guest_binary=prefix + name, launcher=launcher, identity=identity)


def unstage(staged: Staged) -> None:
    """Remove what was staged; agent-env.psd1 above all (the secret)."""
    staged.host_binary.unlink(missing_ok=True)
    for part in (staged.launcher, staged.identity):
        if part is not None:
            part[0].unlink(missing_ok=True)


def update_command(staged: Staged, published: desk_agent.PublishedAgent,
                   rollback: bool = False, prune: bool = False) -> str:
    """The cmd.exe line that runs update-agent.ps1 in the guest. Paths and
    digests only: no secret ever travels on a command line."""
    if not _VERSION_RE.fullmatch(published.desk_version):
        raise SyncError(f"desk_version {published.desk_version!r} is not a plain "
                        "version string; it is not passed to a guest command line")
    if rollback:
        tail = "-Rollback"
    elif prune:
        tail = "-Prune"
    else:
        tail = f'-Source "{staged.guest_binary}"'
        for flag, part in (("Launcher", staged.launcher), ("Identity", staged.identity)):
            if part is not None:
                tail += f' -{flag}Source "{part[1]}" -{flag}Sha256 {part[2]}'
    return (f'powershell -NoProfile -ExecutionPolicy Bypass -File "{staged.guest_script}" '
            f'-Sha256 {published.sha256} -DeskVersion {published.desk_version} {tail}')


def run_update(staged: Staged, published: desk_agent.PublishedAgent,
               rollback: bool = False, prune: bool = False):
    """(exit code, output) of update-agent.ps1."""
    code, out, err = winrm("cmd", update_command(staged, published, rollback, prune),
                           UPDATE_TIMEOUT_S)
    return code, (out + (("\n" + err) if err.strip() else "")).strip()


class Host:
    """The production seams, bundled so the tests can replace them."""
    domain_state = staticmethod(domain_state)
    domain_id = staticmethod(domain_id)
    probe_guest = staticmethod(probe_guest)
    share_source = staticmethod(live_share_source)
    stage = staticmethod(stage)
    unstage = staticmethod(unstage)
    run_update = staticmethod(run_update)
