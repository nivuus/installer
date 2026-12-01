"""What a release requires of the machine, checked before it is laid.

The install engine checks `requires.capabilities` and `requires.features`
once, against the wizard's choices, and installs `apt:`. An update replays
none of that, so a release that asks for more than the version it replaces
used to reach its hooks on a machine that could not run them. This module is
the update's side of the same manifest keys, and nothing beyond them.

What it can know is narrower than what the engine knew, and the rules follow
from that rather than hide it:

  - `requires.packages`: every required package must be installed, and not
    left `failed` by an earlier lay, unless it is laid in the same batch.
  - `requires.capabilities` and `requires.features`: what the INSTALLED
    version already required was granted when it was installed (or vouched
    for by the operator who adopted it) and is not asked again. It could not
    be measured again anyway: a passthrough package hides from the host the
    very hardware it required (the console's NVMe leaves /sys/block once
    vfio-pci owns it), and the machine keeps no record of the features the
    wizard selected. Only what the release ADDS is checked. An added
    capability is measured on the running machine. An added feature cannot
    be verified at all, for want of that record, and is refused by name.
  - `apt:`: a manifest's apt list is what its hooks need, and the engine
    installs it before any install hook runs, a failure being fatal
    (install-engine/steps/packages.py::_install_declared_apt). The update
    does the same: every package the release DECLARES that dpkg does not
    report installed is installed before the lay, and a failure refuses the
    release. Every declared name is looked up, not only what the release
    adds over the installed version: a package laid by hand and adopted
    never went through the engine, so a dependency it declared from its
    first version was never installed by anyone - desk's coturn, measured
    on 2026-12-01, was absent through every desk update since adoption
    while desk's install hook kept writing /etc/turnserver.conf for it.
"""
from __future__ import annotations

import os
import subprocess

from . import state as state_mod
from .capabilities import detect_capabilities
from .manifest import Manifest

DPKG_TIMEOUT = 60
# apt-get update plus a download and a postinst: minutes on a slow mirror.
APT_TIMEOUT = 900
# apt's own diagnosis ("E: Unable to locate package x") is on its last lines.
APT_TAIL_LINES = 8


class RequirementError(RuntimeError):
    """Raised when the machine does not meet what a release requires."""


def _added(new: tuple, old: tuple) -> list[str]:
    return sorted(set(new) - set(old))


def check_packages(staged: list[Manifest], current_state: dict) -> None:
    """Refuse a release whose required packages are missing or failed."""
    batch = {manifest.name for manifest in staged}
    for manifest in staged:
        for dependency in manifest.packages:
            record = current_state.get(dependency)
            if record is None:
                raise RequirementError(f"{manifest.name}: requires package "
                                       f"{dependency!r}, which is not installed")
            if (dependency not in batch
                    and state_mod.status(record) == state_mod.FAILED):
                raise RequirementError(f"{manifest.name}: requires package "
                                       f"{dependency!r}, whose last update failed")


def check_machine(staged: Manifest, installed: Manifest, hw: dict) -> None:
    """Refuse a release that adds a capability or a feature the machine lacks."""
    what = f"{staged.name}: release {staged.version}"
    added = _added(staged.capabilities, installed.capabilities)
    missing = [c for c in added if c not in detect_capabilities(hw)]
    if missing:
        raise RequirementError(
            f"{what} requires hardware this machine does not have: "
            f"{', '.join(missing)} (not required by the installed "
            f"{installed.version})")
    added = _added(staged.features, installed.features)
    if added:
        raise RequirementError(
            f"{what} requires installer feature(s) the installed "
            f"{installed.version} did not: {', '.join(added)}. This machine "
            "keeps no record of the features it was installed with, so they "
            "cannot be verified and the release is not laid")


def dpkg_installed(names: list[str], run=subprocess.run) -> set[str]:
    """The subset of `names` satisfied by an installed package.

    A name counts when a package of that name is installed OR an installed
    package Provides it: manifests may name a virtual package (console
    declares `qemu-kvm`, which trixie only offers as a Provides of
    qemu-system-x86), and dpkg-query never reports a virtual name as
    installed - asking for it by name would reinstall nothing at every
    update, forever. So every installed package is listed once, with what
    it provides, rather than querying the names themselves.
    """
    proc = run(["dpkg-query", "-W", "-f",
                "${Package}\t${db:Status-Status}\t${Provides}\n"],
               capture_output=True, text=True, timeout=DPKG_TIMEOUT)
    if proc.returncode != 0:
        raise OSError(f"dpkg-query exited {proc.returncode}: "
                      f"{(proc.stderr or '').strip()[:200]}")
    satisfied = set()
    for line in proc.stdout.splitlines():
        package, _, rest = line.partition("\t")
        status, _, provides = rest.partition("\t")
        if status != "installed":
            continue
        satisfied.add(package.split(":")[0])
        for entry in provides.split(","):
            virtual = entry.strip().split(" ")[0]
            if virtual:
                satisfied.add(virtual)
    return {name for name in names if name in satisfied}


def missing_apt(staged: Manifest, query=dpkg_installed) -> list[str]:
    """apt packages the release declares that are not installed here."""
    declared = sorted(set(staged.apt))
    if not declared:
        return []
    try:
        present = query(declared)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RequirementError(
            f"{staged.name}: release {staged.version} declares apt package(s) "
            f"{', '.join(declared)} and dpkg-query could not say whether they "
            f"are installed ({exc})") from exc
    return [name for name in declared if name not in present]


# A package's own hook may have laid a file the Debian package ships as a
# conffile before the package is installed: desk writes /etc/turnserver.conf,
# coturn's conffile. dpkg then stops on its "created by you or by a script"
# prompt, which DEBIAN_FRONTEND does not answer: measured in debian:trixie,
# `apt-get install -y coturn </dev/null` fails with "end of file on stdin at
# conffile prompt" (exit 100). Keep the file on disk - the hook owns it and
# rewrites it at the lay anyway - and never let dpkg wait on a terminal.
APT_DPKG_OPTIONS = ("-o", "Dpkg::Options::=--force-confdef",
                    "-o", "Dpkg::Options::=--force-confold")


def _apt(argv: list[str], run) -> subprocess.CompletedProcess:
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    return run(argv, capture_output=True, text=True, env=env,
               stdin=subprocess.DEVNULL, timeout=APT_TIMEOUT, check=False)


def _tail(proc) -> str:
    text = "\n".join(part.strip() for part in (proc.stdout or "", proc.stderr or "")
                     if part.strip())
    return "\n".join(text.splitlines()[-APT_TAIL_LINES:])


def install_apt(staged: Manifest, names: list[str], run=subprocess.run) -> None:
    """Install `names` for `staged`, or raise RequirementError naming both.

    The lists are refreshed first: on a running machine they may be weeks
    old, and a stale list fails exactly like an unknown name.
    """
    what = f"{staged.name}: release {staged.version}"
    for argv in (["apt-get", "update"], ["apt-get", "install", "-y", *APT_DPKG_OPTIONS, *names]):
        try:
            proc = _apt(argv, run)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RequirementError(
                f"{what} needs apt package(s) {', '.join(names)}: "
                f"{' '.join(argv[:2])} could not run ({exc})") from exc
        if proc.returncode != 0:
            tail = _tail(proc)
            raise RequirementError(
                f"{what} needs apt package(s) {', '.join(names)}: "
                f"{' '.join(argv[:2])} failed (exit {proc.returncode})"
                + (f"\n{tail}" if tail else ""))
