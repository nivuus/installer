"""Precise hardware detection for the console package.

The ENGINE detects capabilities - coarse, generic, enough to decide whether
this package may be offered at all: is there an IOMMU, a discrete GPU, a
spare NVMe. It cannot delegate that, because it must answer
`requires.capabilities` before running any of this package's code.

What lives here is the precise half: which PCI functions share the GPU's
slot, which NVMe controller is free of the host's own root filesystem, which
CPUs to hand to the guest. The package refines what the engine handed it; it
does not redo it.

The detail is split by subject, and this module re-exports every name, which
is where resolve, activate, guest/domain.py and the suites reach them:

  hw_probe.py    _run, _read_int, HardwareError (the leaf, see why there)
  hw_pci.py      lspci parsing: discrete GPUs, slot functions, vfio-pci ids
  hw_block.py    sysfs block devices: PCI address, size, the host root
  hw_nvme.py     the passthrough NVMe: parse, select, resolve
  hw_cpu.py      CPU topology and the nohz_full isolation plan
  hw_smbios.py   the host's DMI tables for libvirt's <sysinfo>
"""
from __future__ import annotations

from hw_block import (  # noqa: F401
    SYSFS_BLOCK_ENV, _device_to_pci_address, _sysfs_block_root,
    _whole_disk_name, block_device_for_pci_address, block_device_size_bytes,
    host_root_pci_addresses, pci_address_for_device)
from hw_cpu import (  # noqa: F401
    _validate_performance_cpus, cpu_ranges, cpu_topology, isolation_plan)
from hw_nvme import (  # noqa: F401
    parse_nvme_controllers, passthrough_nvme, resolve_passthrough_nvme,
    select_passthrough_nvme)
from hw_pci import (  # noqa: F401
    _clean_lspci_desc_from_nn, list_gpus, parse_gpus, parse_pci_functions,
    pci_slot_functions, pci_slot_ids, vfio_ids_for_slot)
from hw_probe import HardwareError, _read_int, _run  # noqa: F401
from hw_smbios import DMI_ROOT, _DMI_TABLES, _read_dmi, host_smbios  # noqa: F401
