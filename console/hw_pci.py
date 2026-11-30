"""PCI functions read from `lspci -nn`: discrete GPUs and the slot they share.

What VFIO passthrough needs from the GPU's slot: the vendor:device ids for
vfio-pci.ids, and every function's address for a libvirt <hostdev>. Parsing is
split from detection so it can be tested on captured lspci text.
_clean_lspci_desc_from_nn is the one lspci label parser; hw_nvme.py reuses it.
"""
from __future__ import annotations

import re

from hw_probe import _run


# --------------------------------------------------------------------------- #
# GPU discovery (coarse)                                                      #
# --------------------------------------------------------------------------- #
def parse_gpus(raw: str) -> list[dict]:
    """Discrete GPUs, coarsely - enough for the `gpu-discrete` capability.

    Deliberately WITHOUT the slot's vendor:device ids: those are what
    vfio-pci.ids needs, and pci_slot_ids()/vfio_ids_for_slot() below derive
    them from the slot this returns, in this package's own resolve phase.

    This mirrors installer/common/hardware.py::list_gpus(), copied rather
    than imported per hw_probe.py's module docstring - domain.py calls list_gpus()
    directly, after the reboot, on a host that may never have had the
    installer on it. Parsing is split from detection (unlike the engine's
    copy) the same way parse_pci_functions/parse_nvme_controllers already are
    (the latter in hw_nvme.py): it is the only way to test GPU classification without the
    right hardware attached. Reuses _clean_lspci_desc_from_nn instead of a
    second quoted-field parser, so list_gpus() below reads `lspci -nn`
    output - already this module's convention - rather than `-nnmm`.

    NOT identical output to the engine's copy: `slot`, `vendor` and
    `discrete` carry the same values (verified on real hardware), but
    `description` does not - `-nn` + _clean_lspci_desc_from_nn drops the
    bracketed [vendor:device] id text that `-nnmm` keeps (e.g. here
    "Intel Corporation AlderLake-S GT1" against the engine's
    "Intel Corporation [8086] AlderLake-S GT1 [4680]"). Harmless today:
    list_gpus() has exactly one caller in this package - guest/domain.py:226,
    which reads `discrete` and `slot` and never `description`. (hooks/
    resolve.py reads the GPU out of the `hw` snapshot the engine hands it, so
    it goes through the engine's copy, not this one.) If a caller starts
    reading `description`, this divergence is exactly what to check first.
    """
    gpus = []
    for line in raw.splitlines():
        # Match VGA/3D/Display controller class entries.
        if not re.search(r"(VGA compatible|3D|Display) controller", line):
            continue
        parts = line.split()
        if not parts:
            continue
        slot = parts[0]
        desc = _clean_lspci_desc_from_nn(line)
        low = desc.lower()
        # Word boundaries matter: "Corporation" contains the substring "ati".
        if "nvidia" in low:
            vendor = "nvidia"
        elif re.search(r"\b(amd|ati|radeon)\b|advanced micro devices", low):
            vendor = "amd"
        elif "intel" in low:
            vendor = "intel"
        else:
            vendor = "other"
        # Treat Intel iGPU as non-discrete (usually the host display).
        discrete = vendor in ("nvidia", "amd")
        gpus.append(
            {
                "slot": slot,
                "description": desc,
                "vendor": vendor,
                "discrete": discrete,
            }
        )
    return gpus


def list_gpus() -> list[dict]:
    """parse_gpus applied to this machine."""
    return parse_gpus(_run(["lspci", "-nn"]))


# --------------------------------------------------------------------------- #
# GPU / PCI slot functions (for VFIO passthrough)                            #
# --------------------------------------------------------------------------- #
def pci_slot_ids(slot: str) -> list[str]:
    """All vendor:device IDs sharing the GPU's slot (e.g. 10de:2786,10de:22bc).

    GPU passthrough requires binding every function in the slot to vfio-pci, so
    we gather the GPU video function plus the co-located HDMI audio function.
    """
    # slot is like "01:00.0"; the slot prefix is "01:00".
    slot_prefix = slot.rsplit(".", 1)[0]
    raw = _run(["lspci", "-nn", "-D"])
    ids: list[str] = []
    if not raw:
        return ids
    for line in raw.splitlines():
        # Lines look like: 0000:01:00.0 VGA ... [10de:2786] (rev a1)
        addr = line.split()[0]
        # Strip optional domain (0000:).
        addr_no_domain = addr.split(":", 1)[1] if addr.count(":") == 2 else addr
        if addr_no_domain.rsplit(".", 1)[0] != slot_prefix:
            continue
        m = re.search(r"\[([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\]", line)
        if m:
            pair = f"{m.group(1).lower()}:{m.group(2).lower()}"
            if pair not in ids:
                ids.append(pair)
    return ids


def parse_pci_functions(raw: str, slot: str) -> list[dict]:
    """Every PCI function sharing `slot`, decomposed for libvirt <address>.

    `pci_slot_ids` returns vendor:device pairs, which is what vfio-pci.ids
    needs. A <hostdev> needs the address instead, split into domain/bus/slot/
    function and hex-prefixed. `slot` may be "01:00.0" or "0000:01:00.0".

    Sorted by function number so generated <hostdev> entries keep a stable
    order across runs.
    """
    wanted = slot.split(":", 1)[1] if slot.count(":") == 2 else slot
    wanted_prefix = wanted.rsplit(".", 1)[0]
    found = []
    for line in raw.splitlines():
        parts = line.split()
        if not parts:
            continue
        addr = parts[0]
        if addr.count(":") != 2:
            continue
        domain, bus, rest = addr.split(":")[0], addr.split(":")[1], addr.split(":")[2]
        if f"{bus}:{rest}".rsplit(".", 1)[0] != wanted_prefix:
            continue
        dev, func = rest.split(".", 1)
        m = re.search(r"\[([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\]", line)
        found.append(
            {
                "address": addr,
                "domain": f"0x{domain}",
                "bus": f"0x{bus}",
                "slot": f"0x{dev}",
                "function": f"0x{int(func, 16):x}",
                "id": f"{m.group(1).lower()}:{m.group(2).lower()}" if m else "",
                "description": _clean_lspci_desc_from_nn(line),
            }
        )
    return sorted(found, key=lambda f: f["function"])


def _clean_lspci_desc_from_nn(line: str) -> str:
    """Human label from an `lspci -nn` line: the text between ': ' and ' ['."""
    after_colon = line.split(": ", 1)[1] if ": " in line else line
    return re.sub(r"\s*\[[0-9a-fA-F]{4}:[0-9a-fA-F]{4}\].*$", "", after_colon).strip()


def pci_slot_functions(slot: str) -> list[dict]:
    """parse_pci_functions applied to this machine."""
    return parse_pci_functions(_run(["lspci", "-nn", "-D"]), slot)



def vfio_ids_for_slot(slot: str) -> list[str]:
    """Every vendor:device id sharing `slot`, for vfio-pci.ids.

    Passthrough binds the WHOLE slot: a GPU and its HDMI-audio function are
    separate PCI functions in the same IOMMU group, and leaving one on the
    host driver makes the group unassignable.
    """
    return pci_slot_ids(slot)
