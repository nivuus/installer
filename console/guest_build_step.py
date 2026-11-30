"""The `build` step: whether the unattended ISO is current, and building it.

Split out of guest_steps.py, which wires ImageBuild into the step list. The
predicate and the run stay side by side here, with the failures they prevent.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping

from guest_fingerprint import (build_fingerprint, build_is_current,
                               build_stamp_path, package_inputs, payload_tree,
                               write_build_stamp)
from guest_step import GuestBuildError
from qemu_access import (grant_qemu_access, grant_qemu_ancestor_traverse,
                         grant_qemu_traverse)
from windows_medium import media_identity


@dataclass
class ImageBuild:
    """The `build` step of one plan: the closures guest_steps.plan_steps()
    used to define, with the plan's paths and collaborators as fields."""
    answers: Mapping[str, object]
    data_gib: int
    root: Path
    source_iso: str
    payload_dir: Path
    iso_out: Path
    command: list[str]
    runner: Callable[..., None]
    qemu_owner: Callable[[], tuple[int, int]]
    chown: Callable[[str, int, int], None]
    chmod: Callable[[str, int], None]
    refuse_implicit_wipe: Callable[[], None]
    answer_iso_consumed: Callable[[], bool]
    build_inputs: Mapping[str, str] | None = None
    grant_ancestors: Callable[[Path, int], None] = grant_qemu_ancestor_traverse
    inputs_cache: dict[str, Mapping[str, str]] = field(default_factory=dict)

    @property
    def stamp(self) -> str:
        return build_stamp_path(str(self.iso_out))

    # build.py stages driver copies (~1.8 GiB) under tempfile's default
    # location, which is /tmp unless TMPDIR says otherwise - and on this
    # host /tmp is a 10 GiB tmpfs, already 97% full (see
    # docs/claude/host-stability-incidents.md, tmpfs/swap notes for the same
    # class of failure). stage_dir sits on the
    # SAME filesystem as iso_out (both under the workdir, on the data disk),
    # so the fix is also cheaper than a cross-filesystem TMPDIR would be:
    # build.py's tempfile.TemporaryDirectory ends with an os.replace/rename
    # of the finished ISO, and rename() only avoids a full copy when source
    # and destination share a filesystem.
    @property
    def stage_dir(self) -> Path:
        return self.root / "tmp"

    def resolved_inputs(self) -> Mapping[str, str]:
        if self.build_inputs is not None:
            return self.build_inputs
        if "value" not in self.inputs_cache:
            self.inputs_cache["value"] = package_inputs()
        return self.inputs_cache["value"]

    def fingerprint(self) -> str:
        return build_fingerprint(
            iso=media_identity(self.source_iso),
            payload_files=payload_tree(str(self.payload_dir)),
            answers=self.answers, data_gib=self.data_gib,
            build_inputs=self.resolved_inputs())

    # ACCESS IS A PROPERTY OF THE ARTEFACTS - the workdir, the copied
    # Windows medium, the built ISO - not a side effect of having just built
    # them. qemu needs the two media openable and the workdir traversable
    # every time `start` runs, whether this run just produced the ISO or
    # found it already current from a previous one. So this is called from BOTH branches
    # below: at the end of a fresh build, and from build_done()'s own
    # "already current" branch - the one case a chown-only-in-run() version
    # would silently skip forever (an ISO built once, correctly owned, then
    # copied back by an operator as root, would stay root-owned across every
    # later activation retry, since build_done() would keep saying "done").
    #
    # source_iso (the copied Windows medium, root:root from install.py's
    # plain copy - see copy_windows_medium's own docstring) is included
    # here, not only iso_out: `define`/`start` open BOTH media, and the
    # 2026-08-28 field measurement hit "Permission denied" on each of them
    # in turn, one manual chown apiece.
    #
    # Three grants, on purpose, because the needs differ. The FILES change
    # owner (qemu opens them; the mode stays 0600, they carry the product
    # key and two passwords). The WORKDIR only gains `o+x`: qemu has to walk
    # through it, not own it - owning it would let a compromised qemu rename
    # `secrets/` aside and substitute its own. See
    # qemu_access.grant_qemu_traverse. Its ANCESTORS gain a traverse-only ACL
    # entry for qemu's uid where one blocks it: they belong to whichever
    # component created them first (/var/lib/nivuus was 0750 on 2026-11-30,
    # and qemu could not open windows-source.iso). See
    # qemu_access.grant_qemu_ancestor_traverse.
    def ensure_qemu_owned(self) -> None:
        owner = self.qemu_owner()
        grant_qemu_access([self.source_iso, self.iso_out], owner, self.chown)
        grant_qemu_traverse(self.root, self.chmod)
        self.grant_ancestors(self.root, owner[0])

    def build_done(self) -> bool:
        # THE GUARD IS TRAVERSED BEFORE THE SHORTCUT, not only inside
        # build_run(). Called only from there, it was skipped entirely
        # whenever this predicate said True - and this predicate says True
        # exactly when an ISO is already built and stamped. That ISO is
        # itself a WIPE ISO when the answers that produced it carried no
        # disk mode (the fingerprint covers `answers`, so the same
        # mode-less answers re-validate their own erasing image), and the
        # pipeline would then walk straight from `secrets` to `define` and
        # `start` without the question ever being asked. Harmless while no
        # ISO exists; live the day a rebuild is actually attempted, which
        # is the one day this guard is for.
        #
        # Raising from a predicate is the established shape here, not a new
        # liberty: see ensure_qemu_owned() above, allowed to raise for the
        # same reason - returning False would send the caller into a full
        # rebuild for a problem a rebuild cannot fix. activate.py's
        # run_steps() calls already_done() inside its classified region
        # precisely so this reaches an operator as one named line.
        self.refuse_implicit_wipe()
        if self.answer_iso_consumed():
            # A STEADY CONSOLE NEVER GETS AN ANSWER ISO, whatever else is on
            # disk. guest-ready-watch.py deletes the ISO (it carries the
            # product key and two passwords) right after redefining the
            # domain without its install media; a media-less domain wired to
            # this disk has no reader for one, so building it would only put
            # the secrets back on disk, for nobody. Asked FIRST, not only
            # when the file is absent: a leftover ISO with a stale
            # fingerprint on a steady console is no reason to write a fresh
            # one either. Anything else (no domain, a domain still carrying
            # media, another disk) needs the ISO.
            return True
        if not self.iso_out.is_file():
            return False
        try:
            expected = self.fingerprint()
        except (GuestBuildError, OSError):
            return False        # cannot tell => rebuild, never skip
        if not build_is_current(self.stamp, expected):
            return False
        # Unlike every other predicate of the guest build, this call is allowed
        # to raise instead of folding into "not done": returning False here
        # would send the caller into a full rebuild (real minutes, real I/O)
        # for a problem a rebuild cannot fix - the bytes are already right,
        # only the owner would still be wrong once it finished. A named
        # GuestBuildError, raised immediately, is the honest answer.
        self.ensure_qemu_owned()
        return True

    def build_run(self) -> None:
        # FIRST, and deliberately here rather than in plan_steps' body:
        # plan_steps() "Runs nothing" (see its docstring) and must stay free
        # of side effects, while the only honest test of "is a wipe about to
        # happen" is build_done(), which reasserts qemu ownership and can
        # chown. Refusing here also keeps an idempotent re-activation green:
        # a console whose ISO is already stamped never reaches this function
        # at all, because the step is skipped. Nothing is destroyed until
        # `start` boots Setup, two steps later, so this is early enough.
        self.refuse_implicit_wipe()
        media_identity(self.source_iso)      # refuse a missing medium by name
        self.stage_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, TMPDIR=str(self.stage_dir))
        self.runner(self.command, env=env)
        write_build_stamp(self.stamp, self.fingerprint())
        self.ensure_qemu_owned()
