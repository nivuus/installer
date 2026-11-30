"""The host's view of the Windows domain: its state, its XML, its address.

Split out of guest-ready-watch.py, whose module docstring explains why the
guest's address is read from the host's neighbour table and never from
`virsh domifaddr`. Everything here asks the host (libvirt, iproute2, a TCP
connect), never the guest itself; that is guest_ready_marker.py.
"""
from __future__ import annotations

import os
import re
import socket
import subprocess

VM_NAME = "Windows"
WINRM_PORT = 5985
PORT_PROBE_TIMEOUT_S = 3

_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
# Both single and double quotes are tolerated even though every real sample
# measured on this host used single quotes (virsh dumpxml AND the Step-2
# test double agree) - a defensive margin against a libvirt version that
# quotes XML attributes differently costs nothing here.
_MAC_RE = re.compile(r"mac address=['\"]([0-9a-fA-F:]+)['\"]")
_BRIDGE_RE = re.compile(r"source bridge=['\"]([^'\"]+)['\"]")


def query_domstate(vm_name: str = VM_NAME, run=subprocess.run) -> str:
    """The domain's state, or "" when libvirt cannot answer.

    LC_ALL=C keeps the state string in English ('shut off', 'running');
    "" (never a real state string) is what an unreachable libvirtd and an
    absent domain both look like, and classify() treats both as
    NOT_STARTED - there is nothing here to distinguish them by, and both
    call for the same operator reaction (go look at the hooks/libvirtd).
    """
    proc = run(["virsh", "domstate", vm_name], capture_output=True,
               text=True, env=dict(os.environ, LC_ALL="C", LANG="C"))
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def query_dumpxml(vm_name: str = VM_NAME, run=subprocess.run, *,
                  inactive: bool = False) -> str:
    """The domain's XML, or "" when libvirt cannot answer - same convention
    as query_domstate(). Live by default: the running instance's MAC and
    bridge are what find_guest_ip() needs. `inactive` reads the persistent
    definition instead - see query_definition()."""
    argv = ["virsh", "dumpxml"] + (["--inactive"] if inactive else []) + [vm_name]
    proc = run(argv, capture_output=True, text=True,
               env=dict(os.environ, LC_ALL="C", LANG="C"))
    if proc.returncode != 0:
        return ""
    return proc.stdout or ""


def query_definition(vm_name: str = VM_NAME, run=subprocess.run) -> str:
    """The domain's PERSISTENT definition (`virsh dumpxml --inactive`).

    What the install media questions are about: which answer ISO the
    definition about to be replaced names, and whether an installation is
    defined at all. The live XML keeps the media the running guest was
    started with until it powers off, so read live, a domain this watch had
    already redefined media-less still named nivuus-unattend.iso - and on
    2026-11-30 a re-armed tick redefined it again and unlinked the answer
    ISO a concurrent activation had just rebuilt at that same path.
    """
    return query_dumpxml(vm_name, run=run, inactive=True)


def query_neigh(bridge: str, run=subprocess.run) -> str:
    """Raw `ip neigh show dev <bridge>` output, or "" on failure.

    NOTE the measured format gotcha: with the `dev <bridge>` filter applied,
    iproute2 OMITS the `dev <bridge>` token from each line (it is redundant
    once filtered) - only the unfiltered `ip neigh show` includes it. Both
    were measured on this host (iproute2-6.15.0) for Task 1's Step 1. The
    parser in find_guest_ip() below never assumes that token is present.
    """
    proc = run(["ip", "neigh", "show", "dev", bridge], capture_output=True,
               text=True, env=dict(os.environ, LC_ALL="C", LANG="C"))
    if proc.returncode != 0:
        return ""
    return proc.stdout or ""


def find_guest_ip(vm_name: str = VM_NAME, run=subprocess.run,
                  dumpxml=None, neigh=None) -> str | None:
    """The guest's IPv4, found through the host's neighbour table rather
    than through any of libvirt's own IP-discovery sources - see
    guest-ready-watch.py's docstring for why none of those (agent, lease, arp) can ever answer on
    this topology, measured on the running production VM.

    What DOES work, measured the same day: the domain XML declares its own
    MAC address and bridge; the host's neighbour table on that bridge
    associates the MAC with an IP once the guest has spoken at all (DHCP
    request, gratuitous ARP, any traffic) - no libvirt network, no guest
    agent channel, required. A MAC absent from the table means the guest
    has not spoken yet, which is a state to report (see classify()), not an
    error to raise - so this returns None, never raises, on every miss.

    IPv6 neighbour entries carry the SAME MAC (link-local, always present
    once a guest is up) and are deliberately skipped: returning one would
    send the WinRM probe (see probe_port()) to an address the guest is not
    listening on.

    `dumpxml`/`neigh` are injected as bare callables - dumpxml() takes no
    argument, neigh(bridge) takes the bridge name found in the XML - rather
    than a `run=` shim, so tests can hand back literal strings without also
    reimplementing subprocess.CompletedProcess. See
    test_console_guest_ready.py.
    """
    dumpxml = dumpxml or (lambda: query_dumpxml(vm_name, run=run))
    neigh = neigh or (lambda bridge: query_neigh(bridge, run=run))

    xml = dumpxml() or ""
    mac_match = _MAC_RE.search(xml)
    bridge_match = _BRIDGE_RE.search(xml)
    if not mac_match or not bridge_match:
        return None
    mac = mac_match.group(1).lower()
    bridge = bridge_match.group(1)

    table = neigh(bridge) or ""
    for line in table.splitlines():
        tokens = line.split()
        if not tokens:
            continue
        ip = tokens[0]
        if ":" in ip:
            # IPv6 - never returned, see the docstring above.
            continue
        lower_tokens = [t.lower() for t in tokens]
        if "lladdr" not in lower_tokens:
            continue
        lladdr_idx = lower_tokens.index("lladdr")
        if lladdr_idx + 1 >= len(tokens):
            continue
        if lower_tokens[lladdr_idx + 1] == mac:
            return ip
    return None


def probe_port(ip: str, port: int = WINRM_PORT,
               timeout: float = PORT_PROBE_TIMEOUT_S) -> bool:
    """A plain TCP connect - WinRM's own protocol is not spoken here, only
    reachability. Used as a cheap pre-check before attempting the slower
    WinRM session in read_marker(): since 00-bootstrap.ps1, a reachable
    port only proves the guest is alive, never that it is done - see
    guest-ready-watch.py's module docstring."""
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False
