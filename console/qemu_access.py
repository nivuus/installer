"""What lets qemu open the guest-build artefacts: its owner, and two grants.

Split out of guest_steps.py. The `build` step (guest_build_step.py) applies
both grants every time it reports the ISO built or current.
"""
from __future__ import annotations

import os
import pwd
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

    SCOPE, stated because it is a real limit and not an oversight: only
    THIS directory. qemu resolves the full path, so every ancestor must be
    traversable too, and this does not walk up - exactly as the chown it
    replaces did not. On a fresh install the chain is fine (the parents are
    created by mkdir(parents=True) under the installer's umask, 0755), but
    a pre-existing `/var/lib/nivuus` left at 0750 by another Nivuus
    component - this development host has one, created 2026-08-16 by the
    hardware blackbox - would block qemu one level up, with the same
    "Permission denied" and nothing here to say so. Widening an ancestor
    that belongs to another component is deliberately NOT done blind; if
    the field ever hits it, the fix is to decide the mode of
    /var/lib/nivuus once, where it is created.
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
