"""Which NVMe controller is handed to the Windows guest.

The operator's `dedicated_nvme` answer drives the choice; the host-root
exclusion is an assertion on it (see select_passthrough_nvme). Pure parsing
and selection are split from the machine-reading passthrough_nvme() so both
are testable on captured lspci text.
"""
from __future__ import annotations

import re
from typing import Optional

from hw_block import host_root_pci_addresses
from hw_pci import _clean_lspci_desc_from_nn, parse_pci_functions
from hw_probe import HardwareError, _run


def parse_nvme_controllers(raw: str) -> list[dict]:
    """NVMe controllers (PCI class 0108) from `lspci -nn -D` output.

    lsblk cannot see the passthrough disk: it is bound to vfio-pci and has no
    block device. PCI class is the only view that shows both.
    """
    out = []
    for line in raw.splitlines():
        if "[0108]" not in line:
            continue
        parts = line.split()
        if not parts or parts[0].count(":") != 2:
            continue
        m = re.search(r"\[([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\]\s*(?:\(rev|$)", line)
        out.append(
            {
                "address": parts[0],
                "id": f"{m.group(1).lower()}:{m.group(2).lower()}" if m else "",
                "description": _clean_lspci_desc_from_nn(line),
            }
        )
    return sorted(out, key=lambda c: c["address"])


def select_passthrough_nvme(controllers: list[dict],
                            host_addresses: Optional[set[str]],
                            wanted_address: Optional[str] = None) -> dict:
    """The NVMe controller to hand over, chosen by the OPERATOR when possible.

    `wanted_address` is the PCI address behind the `dedicated_nvme` answer.
    It DRIVES the choice; the host-root exclusion is then an assertion on
    that choice, not the way the choice is made. The inversion is not
    cosmetic - it is what makes this usable from the installer ISO, which is
    the package's primary path. On a live medium the host root is the live
    image, not a PCI disk, so `host_addresses` is None on EVERY machine and
    a selector that derives from it can only ever refuse. The operator's
    answer is the one piece of information that exists on both paths.

    `host_addresses` is therefore allowed to be None (root not traceable):
    the safety assertion simply does not apply, and must not become a
    refusal on its own.

    With no answer to go on, the old behaviour stands as a fallback:
    auto-select when exactly one candidate is unambiguous, refuse otherwise.
    The selected disk is wiped by the Windows installer, so an ambiguous
    answer must be an error, never a best effort.
    """
    if not controllers:
        raise HardwareError("no NVMe controller found (PCI class 0108)")

    known = [c["address"] for c in controllers]
    if wanted_address:
        chosen = next((c for c in controllers
                       if c["address"] == wanted_address), None)
        if chosen is None:
            raise HardwareError(
                f"the dedicated device resolves to PCI address "
                f"{wanted_address}, which is not an NVMe controller; the "
                f"NVMe controllers on this machine are: {known}")
        if host_addresses and chosen["address"] in host_addresses:
            raise HardwareError(
                f"the dedicated device ({wanted_address}) backs the host root "
                "filesystem; it cannot be handed to the guest")
        return chosen

    if not host_addresses:
        raise HardwareError(
            "host root not identified and no dedicated NVMe was named; "
            "cannot safely select a passthrough device")
    candidates = [c for c in controllers if c["address"] not in host_addresses]
    if not candidates:
        raise HardwareError(
            "every NVMe controller backs the host root; none can be passed "
            f"through: {known}"
        )
    if len(candidates) > 1:
        raise HardwareError(
            "cannot decide which NVMe to pass through, several candidates: "
            f"{[c['address'] for c in candidates]}"
        )
    return candidates[0]


def resolve_passthrough_nvme(raw: str, host_addresses: Optional[set[str]],
                             wanted_address: Optional[str] = None) -> dict:
    """The passthrough NVMe, decomposed the way a <hostdev> address needs.

    Pure, so it is testable on captured lspci text.
    """
    controller = select_passthrough_nvme(parse_nvme_controllers(raw),
                                         host_addresses, wanted_address)
    functions = parse_pci_functions(raw, controller["address"])
    if not functions:
        raise HardwareError(f"cannot decompose address {controller['address']}")
    # Return the function matching the controller's address (usually function 0, but be explicit)
    matching = next((f for f in functions if f["address"] == controller["address"]), None)
    if matching is None:
        raise HardwareError(f"cannot find function for address {controller['address']}")
    return matching


def passthrough_nvme(wanted_address: Optional[str] = None) -> dict:
    """The NVMe controller to hand to the Windows guest, on this machine.

    An untraceable host root is NOT an error here any more: it is the normal
    state of a live installer medium, where the root is the live image rather
    than a PCI disk. It is passed through as None so select_passthrough_nvme
    can treat the host-root exclusion as an assertion that does not apply,
    instead of a refusal that would fire on every ISO install.
    """
    return resolve_passthrough_nvme(
        _run(["lspci", "-nn", "-D"]), host_root_pci_addresses(), wanted_address
    )
