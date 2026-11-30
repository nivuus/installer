"""Where the console package tree sits on the host, and what it is read for.

Split out of guest-ready-watch.py, which is deployed under /usr/local/sbin
together with the guest_ready_* modules beside it, away from the package tree
it reads at run time: guest/domain.py (the steady-state redefinition),
guest/payload.py (the provision version) and guest/provision_state.py (the
guest's state directory). This leaf imports none of the other guest_ready_*
modules.
"""
from __future__ import annotations

import os
import sys

# installer/packages/discovery.py's PACKAGES_DIR default, plus this
# package's own name (console/nivuus-package.yaml). Copied, not imported:
# guest-ready-watch.py is deployed under /usr/local/sbin/, the same
# reason handle-vm-start.sh and vm-idle-shutdown.sh do not import from
# console/. apply_packages() copies the whole package tree there once, at
# install time, and never removes it - so guest/domain.py is reliably at
# this path on any machine where guest-ready-watch.py itself is running.
DOMAIN_PY = "/opt/nivuus-packages/console/guest/domain.py"


def guest_module(name: str):
    """A module of console/guest/, imported at call time from the package
    tree DOMAIN_PY names (guest-ready-watch.py is deployed under
    /usr/local/sbin, see expected_provision_version())."""
    guest_dir = os.path.dirname(DOMAIN_PY)
    if guest_dir not in sys.path:
        sys.path.insert(0, guest_dir)
    return __import__(name)


def expected_provision_version() -> str:
    """console/guest/payload.py's PROVISION_VERSION, read at call time, not
    copied here - copying it would silently drift the day payload.py bumps
    it for a new build.

    Imported lazily, INSIDE this function rather than at module scope, same
    convention and same reason as domain.py's own lazy HardwareError import
    (see "the lesson that outlives the bug" in
    docs/claude/console-activate-lessons.md): guest-ready-watch.py is
    deployed under /usr/local/sbin/, and a module-scope import
    would make importing it depend on guest/payload.py being on
    sys.path even for callers that never reach READY. DOMAIN_PY already
    names where apply_packages() puts the whole package tree - payload.py
    sits right next to domain.py in that same directory.
    """
    return guest_module("payload").PROVISION_VERSION
