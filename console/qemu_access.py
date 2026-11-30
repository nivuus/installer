"""What lets qemu open the guest-build artefacts: its owner, and three grants.

Split out of guest_steps.py. The `build` step (guest_build_step.py) applies
all three every time it reports the ISO built or current: the media change
owner, the workdir gains `o+x`, and every ancestor of the workdir that the
qemu user cannot walk through gains a traverse-only ACL entry for it.
"""
from __future__ import annotations

import os
import pwd
import subprocess
from pathlib import Path
from typing import Callable

from guest_step import GuestBuildError

# libvirtd's own per-domain runtime-state directory. The libvirt-daemon
# package chowns it, at install time, to the EXACT user/group its qemu
# processes run as - libvirt-qemu on Debian/Arch, qemu on Fedora/RHEL, and
# no two distributions agree on the literal name (measured on this host,
# 2026-08-28: libvirt-qemu, uid 64055). It exists on any libvirt install
# before a single domain has ever run, which is why resolve_qemu_owner()
# below reads IT rather than a hardcoded name or a commented-out default in
# qemu.conf (this host's own /etc/libvirt/qemu.conf has `#user =
# "libvirt-qemu"` - commented, i.e. "use the packaged default" - so parsing
# that file would find nothing on the very host this was written against).
QEMU_STATE_DIR = "/var/lib/libvirt/qemu"


def resolve_qemu_owner(state_dir: str = QEMU_STATE_DIR, *,
                       stat_fn: Callable[[str], os.stat_result] | None = None,
                       getpwuid: Callable[[int], object] | None = None
                       ) -> tuple[int, int]:
    """(uid, gid) qemu itself runs as - READ from the live system, never a
    literal guessed here. See QEMU_STATE_DIR's own comment for why this
    directory, specifically, is the thing to read.

    Two distinct refusals, both naming their cause rather than raising a
    bare OSError/KeyError: the state directory itself is missing or
    unreadable (libvirt is not installed as expected), or it IS readable but
    owned by a uid with no account in the passwd database (an orphaned
    ownership, e.g. after the qemu account was removed). Either way the
    caller gets a sentence naming what was looked at, not a traceback - the
    same rule the whole guest build follows (see guest_steps.py's module
    docstring).

    `stat_fn`/`getpwuid` are injectable so tests never touch the real
    /var/lib/libvirt/qemu directory or the real passwd database.

    CAVEAT, deliberately left as a caveat rather than "fixed": the gid this
    returns is the GROUP THAT OWNS state_dir (e.g. "libvirt-qemu", gid 64055
    on this host), not the qemu ACCOUNT's own primary gid from passwd (e.g.
    "kvm", gid 104 here - measured via `id libvirt-qemu`). They differ, and
    that is fine for what this function is used for (chown'ing files qemu
    itself will open as that same uid; owner-bit access does not depend on
    the group at all) - the production Windows medium this console's own
    hooks read is ALREADY owned by this same directory-owning group, not by
    "kvm". Do not "correct" this to pwd.getpwuid(uid).pw_gid without first
    checking that assumption against the real host.
    """
    stat_fn = stat_fn or os.stat
    getpwuid = getpwuid or pwd.getpwuid
    try:
        info = stat_fn(state_dir)
    except OSError as exc:
        raise GuestBuildError(
            f"cannot determine the user qemu runs as: {state_dir} is not "
            f"readable ({exc.strerror or exc}) - is libvirt-daemon "
            "installed on this host?") from None
    try:
        getpwuid(info.st_uid)
    except KeyError:
        raise GuestBuildError(
            f"cannot determine the user qemu runs as: {state_dir} is owned "
            f"by uid {info.st_uid}, which has no account on this system. "
            "The qemu user account may have been removed after libvirt "
            "was installed.") from None
    return info.st_uid, info.st_gid  # gid: the DIRECTORY's group, see the
    # docstring's CAVEAT above - not pw_gid, on purpose.


def grant_qemu_access(paths: list[Path], owner: tuple[int, int],
                       chown: Callable[[str, int, int], None]) -> None:
    """chown each of `paths` to the user qemu runs as. NEVER touches mode.

    The ISO carries the product key and two passwords in clear (see
    guest/build.py's own printed warning) and is deliberately 0600 - see
    guest_secret_step.write_secrets() and build.py itself for the same rule applied to the
    secret files. Changing the OWNER is enough for the SAME-uid qemu
    process to open a file it does not have group/other access to; widening
    the mode would be a security regression dressed up as a fix.
    """
    uid, gid = owner
    for path in paths:
        try:
            chown(str(path), uid, gid)
        except OSError as exc:
            raise GuestBuildError(
                f"could not hand {path} to the qemu user (uid {uid}): "
                f"{exc.strerror or exc}. qemu would get 'Permission denied' "
                "opening it.") from None


def grant_qemu_traverse(path: Path, chmod: Callable[[str, int], None],
                         stat_fn: Callable[[str], object] | None = None) -> None:
    """Let qemu WALK THROUGH `path`, and nothing more: one added `o+x` bit.

    TRAVERSING ASKS FOR LESS THAN OWNING. The first cut of this fix handed
    the workdir to qemu with the same chown as the two media, which does
    work - but owning a directory is the right to create, rename and delete
    its entries, and this directory contains `secrets/` (0700 root: the
    product key and two passwords in clear). A qemu compromised through one
    of the many surfaces it exposes to a guest could then rename `secrets/`
    aside and substitute its own before the next build read them. The
    execute bit alone grants exactly what qemu actually needs - resolving
    `<workdir>/nivuus-unattend.iso` down to a file it already owns - and
    grants no right over the directory's contents. `secrets/` stays
    unreadable to it on its own 0700.

    Not the READ bit either: listing the directory is not needed to open a
    path that is known in full, so `o+r` would be one more bit than the job
    requires.

    Idempotent by observation, not by hope: the mode is read first and the
    chmod is skipped when the bit is already there, so a workdir an
    operator deliberately widened is never rewritten by a retry.

    SCOPE: only THIS directory. Its ancestors are grant_qemu_ancestor_traverse's
    job, below - they are usually not this package's to chmod.
    """
    stat_fn = stat_fn or os.stat
    try:
        mode = stat_fn(str(path)).st_mode & 0o7777      # type: ignore[attr-defined]
        if mode & 0o001:
            return
        chmod(str(path), mode | 0o001)
    except OSError as exc:
        raise GuestBuildError(
            f"could not make {path} traversable by the qemu user: "
            f"{exc.strerror or exc}. qemu would get 'Permission denied' "
            "resolving the media paths under it.") from None


def read_acl(path: Path) -> str:
    """The POSIX ACL of `path`, as `getfacl` prints it, with numeric ids."""
    return subprocess.run(
        ["getfacl", "--numeric", "--absolute-names", "--omit-header", str(path)],
        check=True, capture_output=True, text=True).stdout


def grant_acl(path: Path, uid: int) -> None:
    """Add a named `u:<uid>:x` entry to `path`'s ACL - traverse, nothing more.

    `-n` with an explicit mask, never setfacl's default recomputation: the
    default sets the mask to the union of the group class, so on a directory
    an operator narrowed with `chmod 700` after a first grant, a re-grant
    would hand the owning group back its `r-x` (measured 2026-11-30). Here
    the mask keeps what it allowed and gains `x` alone; with no mask yet, it
    starts from the group entry, which is what `setfacl -m` would have
    computed on the 0750 directory of the field case.
    """
    group = mask = None
    for line in read_acl(path).splitlines():
        parts = line.split("#", 1)[0].strip().split(":")
        if len(parts) == 3 and parts[0] == "group" and not parts[1]:
            group = parts[2]
        elif len(parts) == 3 and parts[0] == "mask":
            mask = parts[2]
    base = mask or group or "---"
    new_mask = base[:2] + "x"
    subprocess.run(["setfacl", "-n", "-m", f"u:{uid}:x,m::{new_mask}", str(path)],
                   check=True, capture_output=True, text=True)


def _acl_lets_through(acl: str, uid: int) -> bool:
    """Does `acl` hold an EFFECTIVE `x` for `uid` through a named entry?

    Effective, not merely present: a named entry is ANDed with the mask, and
    a later `chmod g-x` on the directory rewrites the mask to drop `x` - the
    entry is still listed, and qemu is blocked again.
    """
    named = mask = None
    for line in acl.splitlines():
        entry = line.split("#", 1)[0].strip()
        parts = entry.split(":")
        if len(parts) != 3:
            continue
        tag, qualifier, perms = parts
        if tag == "user" and qualifier == str(uid):
            named = perms
        elif tag == "mask":
            mask = perms
    return (named is not None and "x" in named
            and (mask is None or "x" in mask))


def _mode_lets_through(info: os.stat_result, uid: int) -> bool:
    mode = info.st_mode
    return bool(mode & 0o001) or (info.st_uid == uid and bool(mode & 0o100))


def _ancestors(path: Path) -> list[Path]:
    """Every directory qemu walks through to reach `path`, root first.

    Both the path as written and its resolved form: a symlinked workdir is
    walked through its link's parents AND its target's.
    """
    seen: list[Path] = []
    for chain in (Path(os.path.abspath(path)), Path(os.path.realpath(path))):
        for parent in reversed(chain.parents):
            if parent not in seen:
                seen.append(parent)
    return seen


def grant_qemu_ancestor_traverse(
        path: Path, uid: int, *,
        stat_fn: Callable[[str], os.stat_result] | None = None,
        read_acl: Callable[[Path], str] = read_acl,
        grant_acl: Callable[[Path, int], None] = grant_acl) -> None:
    """Let the qemu user walk through every ANCESTOR of `path`.

    Why here and not where those directories are created: there is no one
    place. /var/lib/nivuus alone is created, first-come, by the package
    engine's state stamps (installer/packages/state.py), the BIOS tool
    (scripts/bios/nivuus_bios.py), the hardware blackbox (scripts/hw-blackbox.py),
    nivuus/shell's system install (its NIVUUS_SYSTEM_STATE_DIR), the QEMU
    build (console/host/qemu-anti-detection/build-qemu.sh), this package's
    own state writers (guest-ready-watch.py, agent_sync.py, share_heal.py,
    smartmontools_sync.py, guest_requirements.py) and its workdir mkdir -
    none of them sets a mode, so root's umask decides, and it is 027 on a
    hardened host: hence the 0750 measured on 2026-11-30. Fixing
    each creator to 0755 would open the directory to every local account,
    still lose to a creator outside the suite, and say nothing of a
    `guest_workdir` answer placed anywhere else. The need is this package's:
    qemu, and qemu alone, must reach the workdir. So it is granted here, for
    qemu's uid, on whichever ancestor actually blocks it.

    Traverse only, through a named ACL entry: the directory's mode is never
    widened, nothing becomes listable or readable, and every other account
    sees exactly what it saw before. secrets/ stays behind its own 0700.

    Idempotent by observation: an ancestor that already lets qemu through -
    `o+x`, owned by qemu with `u+x`, or an effective named entry - is left
    untouched; the ACL is read only when the mode does not settle it, and
    re-read after a grant to prove it took. A filesystem without ACL support
    or a missing `acl` package is a named refusal, never a silent pass: qemu
    would fail later with a bare "Permission denied".
    """
    stat_fn = stat_fn or os.stat
    for directory in _ancestors(path):
        try:
            if _mode_lets_through(stat_fn(str(directory)), uid):
                continue
            if _acl_lets_through(read_acl(directory), uid):
                continue
            grant_acl(directory, uid)
            granted = _acl_lets_through(read_acl(directory), uid)
        except FileNotFoundError as exc:
            if exc.filename in ("getfacl", "setfacl"):
                raise GuestBuildError(
                    f"cannot let the qemu user (uid {uid}) traverse "
                    f"{directory}: `{exc.filename}` is missing - install the "
                    "`acl` package.") from None
            raise GuestBuildError(
                f"cannot let the qemu user (uid {uid}) traverse {directory}: "
                f"{exc.strerror or exc}") from None
        except subprocess.CalledProcessError as exc:
            raise GuestBuildError(
                f"cannot let the qemu user (uid {uid}) traverse {directory}: "
                f"{(exc.stderr or '').strip() or exc}. qemu would get "
                "'Permission denied' opening the media under it.") from None
        except OSError as exc:
            raise GuestBuildError(
                f"cannot let the qemu user (uid {uid}) traverse {directory}: "
                f"{exc.strerror or exc}") from None
        if not granted:
            raise GuestBuildError(
                f"granted the qemu user (uid {uid}) traverse on {directory}, "
                "but its ACL still does not let it through (a mask without "
                "`x`?) - qemu would get 'Permission denied' opening the "
                "media under it.")
