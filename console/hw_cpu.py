"""CPU topology, and the CPUs handed to the guest on the kernel command line.

cpu_topology() reads /proc/cpuinfo and sysfs; isolation_plan() turns its
`performance_cpus` into the nohz_full= range, refusing a snapshot it cannot
trust rather than emitting a plausible-looking wrong one.
"""
from __future__ import annotations

import re

from hw_probe import HardwareError, _read_int


# --------------------------------------------------------------------------- #
# CPU topology (coarse)                                                       #
# --------------------------------------------------------------------------- #
def cpu_topology() -> dict:
    """CPU topology, coarsely - enough for the `cpu-hybrid` capability.

    Deliberately WITHOUT isolcpus/nohz_full: which CPUs to isolate is only
    knowable by a package that pins vCPUs, and isolation_plan() below derives
    them from `performance_cpus` here.

    Returns {model, total_cpus, hybrid, performance_cpus}.

    Strategy (no hardcoded i9-12900K assumptions):
      * Detect hybrid (Intel P+E) layout from max CPU frequency per core.
      * performance_cpus lists the top-frequency-tier CPUs on a hybrid layout;
        empty on a uniform CPU.

    This mirrors installer/common/hardware.py::cpu_topology(), copied rather
    than imported per hw_probe.py's module docstring - domain.py calls it directly,
    after the reboot, on a host that may never have had the installer on it.
    Not split into a separate parser: unlike list_gpus() it has no
    subprocess-text input to isolate, it reads /proc/cpuinfo and sysfs
    directly.
    """
    import glob

    # /proc/cpuinfo is locale-independent (lscpu output is translated).
    model = ""
    try:
        with open("/proc/cpuinfo") as fh:
            for line in fh:
                if line.startswith("model name"):
                    model = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass

    cpu_dirs = sorted(
        glob.glob("/sys/devices/system/cpu/cpu[0-9]*"),
        key=lambda p: int(re.search(r"cpu(\d+)", p).group(1)),
    )
    cpus = [int(re.search(r"cpu(\d+)", p).group(1)) for p in cpu_dirs]
    total = len(cpus)

    freqs: dict[int, int] = {}
    for cpu in cpus:
        f = _read_int(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/cpuinfo_max_freq")
        if f:
            freqs[cpu] = f

    hybrid = False
    performance_cpus: list[int] = []
    if freqs and len(set(freqs.values())) > 1:
        # Hybrid layout: performance cores are those at the top frequency tier.
        top_freq = max(freqs.values())
        # Allow a small tolerance band (within 5%) for the "performance" tier.
        threshold = top_freq * 0.95
        performance_cpus = sorted(c for c, f in freqs.items() if f >= threshold)
        hybrid = 0 < len(performance_cpus) < total

    return {
        "model": model,
        "total_cpus": total,
        "hybrid": hybrid,
        "performance_cpus": performance_cpus,
    }


# --------------------------------------------------------------------------- #
# CPU isolation plan (for isolcpus / nohz_full)                              #
# --------------------------------------------------------------------------- #
def cpu_ranges(nums: list[int]) -> str:
    """Compress a sorted int list into a kernel range string e.g. '0-7,16'."""
    if not nums:
        return ""
    nums = sorted(set(nums))
    parts = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        parts.append(f"{start}-{prev}" if start != prev else f"{start}")
        start = prev = n
    parts.append(f"{start}-{prev}" if start != prev else f"{start}")
    return ",".join(parts)


def _validate_performance_cpus(performance: list, total: int) -> None:
    """Reject a `performance_cpus` list this module cannot trust.

    isolation_plan's output is emitted onto the kernel command line
    (nohz_full=...). The GRUB allowlist downstream
    (`^[A-Za-z0-9_.,:=/@+-]+$`) exists to stop shell injection, not to judge
    semantic validity - a range like "-1-1" passes it untouched. So this is
    the only place that can catch a malformed CPU snapshot before it reaches
    the boot chain of an installed machine, and it must refuse rather than
    silently filter: dropping the bad entries would still emit a
    plausible-looking range derived from a snapshot just proven untrustworthy,
    and the operator would never learn their machine was mis-detected.
    """
    for value in performance:
        # bool is an int subclass in Python - isinstance(True, int) is True -
        # so True must be rejected explicitly, or it would silently mean CPU 1.
        if isinstance(value, bool) or not isinstance(value, int):
            raise HardwareError(
                f"performance_cpus contains a non-integer entry: {value!r}"
            )
        if value < 0:
            raise HardwareError(
                f"performance_cpus contains a negative CPU number: {value}"
            )
        if total and value >= total:
            raise HardwareError(
                f"performance_cpus contains CPU {value} but total_cpus is {total}"
            )


def isolation_plan(cpu: dict) -> dict:
    """CPUs handed to the guest, as kernel range strings.

    Derived here rather than by the engine because only a package that pins
    vCPUs knows which cores it wants. Emitted as `nohz_full=` only, never
    `isolcpus=`: isolcpus is a BOOT-time parameter, so it would keep those
    CPUs out of the scheduler for the whole uptime and leave the host on the
    remaining cores even while the guest is shut off. The host/guest split is
    dynamic, done by vm-cpu-partition.sh from the libvirt hooks.

    ABSENT versus MALFORMED are deliberately distinguished, the way
    passthrough_nvme() already refuses to guess rather than return an empty
    dict. An absent snapshot ({}, no performance_cpus, no/zero total_cpus) is
    not an error - there is simply nothing to isolate, so this returns an
    empty plan. A PRESENT but invalid performance_cpus (a non-int entry, a
    negative CPU number, or a CPU number >= total_cpus) raises HardwareError:
    see _validate_performance_cpus for why this must refuse rather than
    filter, given where this string ends up.
    """
    performance = cpu.get("performance_cpus") or []
    total = cpu.get("total_cpus") or 0
    if performance:
        _validate_performance_cpus(performance, total)
    if cpu.get("hybrid") and performance:
        isolated = sorted(performance)
    elif total:
        isolated = [c for c in range(total) if c != 0]
    else:
        isolated = []
    ranges = cpu_ranges(isolated)
    return {"isolcpus": ranges, "nohz_full": ranges}
