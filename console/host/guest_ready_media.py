"""The install media: redefining the domain without them, then the answer ISO.

Split out of guest-ready-watch.py, whose main() calls these once the guest
is READY (or to tell an OUTDATED guest from a rebuild in progress). The
timer-stop rule that depends on them - stop only once the redefinition has
actually succeeded and the ISO is gone - stays in main(), next to the
classification it completes.
"""
from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ElementTree

from guest_ready_package import DOMAIN_PY, guest_module


def redefine_steady_state(run=subprocess.run,
                          python_bin: str | None = None) -> bool:
    """Redefine the domain WITHOUT the two install media.

    No --windows-iso/--unattend-iso: domain.py's own install_media() then
    returns None, which is exactly what makes domain_xml() render the
    steady-state definition instead of the install one - see domain.py's
    own docstring on domain_xml(). --replace is unconditional here: by the
    time this runs the domain is necessarily already defined (classify()
    only reaches READY once domstate is 'running'), so guard_replace()
    would refuse without it.

    --keyed-varstore is ALSO unconditional, and just as necessary:
    domain.py's guard_fresh_varstore() otherwise refuses ANY existing NVRAM
    varstore, unconditionally on --replace - and by READY, the varstore at
    domain.py's NVRAM_PATH always exists, because our own earlier `define
    --windows-iso ... --unattend-iso ...` step is what created it. Without
    this flag this call can never succeed even once: it would always hit
    that guard, and the domain would carry its install media forever. See
    guard_fresh_varstore()'s own docstring for why asserting this here -
    and only here - is safe.

    Returns whether the command succeeded; never raises. This is
    best-effort housekeeping - if it fails, the classification already
    reported above (and already saved) must not be undone by it, so a
    failure here is logged by the caller, which must also NOT stop the
    timer: see guest-ready-watch.py's main(), READY branch.
    """
    python_bin = python_bin or sys.executable or "python3"
    proc = run([python_bin, DOMAIN_PY, "define", "--replace",
               "--keyed-varstore"], capture_output=True, text=True)
    return getattr(proc, "returncode", 1) == 0


# guest_steps.py's own name for the answer ISO (`iso_out`, under the guest
# workdir). Copied, not imported: guest-ready-watch.py runs standalone from
# /usr/local/sbin. test_console_guest_ready.py pins it against the path
# guest_steps.plan_steps() really hands to build.py.
ANSWER_ISO_NAME = "nivuus-unattend.iso"


def answer_iso_paths(domain_xml: str) -> list[str]:
    """The answer ISO(s) the domain carries, read from its own definition.

    The workdir is a wizard answer the watch never receives; the domain's
    XML is where the path actually used is written. Only a disk source named
    ANSWER_ISO_NAME counts - never the Windows medium, never anything else
    the domain happens to mount.
    """
    try:
        root = ElementTree.fromstring(domain_xml)
    except ElementTree.ParseError:
        return []
    paths = []
    for source in root.iter("source"):
        path = source.get("file") or ""
        if os.path.basename(path) == ANSWER_ISO_NAME and path not in paths:
            paths.append(path)
    return paths


def remove_answer_iso(paths: list[str], unlink=os.unlink) -> list[str]:
    """Delete each answer ISO; return the paths that could NOT be removed.

    Already gone counts as removed. The running qemu keeps the file open
    until the guest powers off, which unlink does not disturb; the next
    start reads the media-less definition and never looks for it.
    """
    remaining = []
    for path in paths:
        try:
            unlink(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            print(f"guest-ready: could not delete the answer ISO {path}: "
                  f"{exc.strerror or exc}", file=sys.stderr)
            remaining.append(path)
        else:
            print(f"guest-ready: answer ISO deleted ({path}) - it carried "
                  "the product key and two passwords, and the domain no "
                  "longer reads it")
    return remaining


def carries_no_install_media(domain_xml: str) -> bool:
    """True only for a definition that parses AND names no answer ISO.

    "" is what query_dumpxml() returns when libvirt cannot answer, and an
    unparseable definition proves nothing either: both read False, so a
    doubt never lets a guest be declared outdated. The answer ISO is the
    install shape's own mark: guest_steps' `define` attaches it with the
    Windows medium, and redefine_steady_state() removes both."""
    if not domain_xml.strip():
        return False
    try:
        ElementTree.fromstring(domain_xml)
    except ElementTree.ParseError:
        return False
    return not answer_iso_paths(domain_xml)


def outdated_version(marker_text, expected: str, dumpxml_fn) -> str | None:
    """The OLDER provision_version a finished guest carries, when no
    installation can be in progress (see OUTDATED in guest-ready-watch.py);
    else None.

    A marker of another version on a domain that still carries its install
    media is the normal state of a rebuild (the previous run's marker is
    still on the disk until Setup wipes it), never an outdated guest."""
    version = guest_module("provision_state").marker_version(marker_text)
    if version is None or version == expected:
        return None
    return version if carries_no_install_media(dumpxml_fn()) else None
