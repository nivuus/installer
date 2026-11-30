#!/usr/bin/env python3
"""BENCH ONLY - not part of `make test`: boot the real medium once, for real.

What test_console_boot_once.py cannot prove: that THIS host's OVMF honours the
seeded BootNext, boots the no-prompt overlay into Windows Setup with no key,
and takes the disk at the next reset. This script runs the package's own
code (boot_medium.build_boot_medium, boot_once.medium_device_path +
seed_varstore) against a copy of the medium in a throwaway QEMU - no libvirt,
no GPU, never the `Windows` domain, never /var/lib/nivuus/guest.

    [QEMU=/opt/qemu-anti-detection/bin/qemu-system-x86_64] \
    python3 console/tests/bench_boot_once.py /path/to/COPY-of-medium.iso WORKDIR

Needs qemu-system-x86_64 (KVM), qemu-img/qemu-io, 7z, python3-virt-firmware
and /usr/share/OVMF. The emulated NVMe holds an ESP with a signed loader,
standing in for the previous Windows of a REBUILD. Reads OVMF's console from
the serial port: the "BdsDxe: starting Boot####" lines are the record of what
booted. The first-boot screenshot in WORKDIR shows WinPE loading with no key
sent; Setup's own window comes minutes later (5 to 10 on a loaded host),
long after the reset this script issues at 60 s.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "guest")]
import boot_medium  # noqa: E402
import boot_once  # noqa: E402

CODE = "/usr/share/OVMF/OVMF_CODE_4M.secboot.fd"
VARS = "/usr/share/OVMF/OVMF_VARS_4M.ms.fd"
SHIM = "/usr/lib/shim/shimx64.efi.signed"
QEMU = os.environ.get("QEMU", "qemu-system-x86_64")
# The SATA address libvirt gives the medium in the production domain
# (controller 0 at 00:1f.2, unit 1), so the device path is the same one.
DEFINED = ("<domain><devices><disk device='cdrom'><source file='{m}'/>"
           "<target dev='sdb' bus='sata'/>"
           "<address type='drive' controller='0' bus='0' target='0' unit='1'/>"
           "</disk><controller type='sata' index='0'><address type='pci' "
           "domain='0x0000' bus='0x00' slot='0x1f' function='0x2'/>"
           "</controller></devices></domain>")


def disk_with_esp(path: Path) -> None:
    path.unlink(missing_ok=True)
    subprocess.run(["truncate", "-s", "200M", str(path)], check=True)
    subprocess.run(["/usr/sbin/sfdisk", "-q", str(path)], check=True,
                   input=b"label: gpt\nstart=2048, type=uefi\n",
                   capture_output=True)
    subprocess.run(["mkfs.vfat", "--offset", "2048", str(path)], check=True,
                   capture_output=True)
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1")
    target = f"{path}@@1M"
    subprocess.run(["mmd", "-i", target, "::/EFI", "::/EFI/BOOT"], check=True, env=env)
    subprocess.run(["mcopy", "-i", target, SHIM, "::/EFI/BOOT/BOOTX64.EFI"],
                   check=True, env=env)


def qmp(sock: Path, *commands) -> None:
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(sock))
    f = s.makefile("rw")
    f.readline()
    for command in ({"execute": "qmp_capabilities"},) + commands:
        f.write(json.dumps(command) + "\n")
        f.flush()
        f.readline()
    s.close()


def started(serial: Path) -> list[str]:
    text = serial.read_bytes().decode(errors="replace").replace("\r", "\n")
    return [line.split(" from ")[-1] for line in text.splitlines()
            if line.startswith("BdsDxe: starting")]


def main() -> int:
    medium, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    overlay = work / boot_medium.BOOT_MEDIUM_FILENAME
    boot_medium.build_boot_medium(
        str(medium), overlay,
        runner=lambda argv, **k: subprocess.run(argv, check=True))
    path = boot_once.medium_device_path(DEFINED.format(m=overlay), str(overlay))
    varstore = work / "VARS.fd"
    boot_once.seed_varstore(VARS, str(varstore), path)
    nvme = work / "nvme.raw"
    disk_with_esp(nvme)
    serial, sock = work / "serial.log", work / "qmp.sock"
    for leftover in (serial, sock):
        leftover.unlink(missing_ok=True)
    qemu = subprocess.Popen([
        QEMU, "-machine", "q35,smm=on,accel=kvm", "-m", "4096",
        "-smp", "2", "-cpu", "host",
        "-global", "driver=cfi.pflash01,property=secure,value=on",
        "-drive", f"if=pflash,format=raw,readonly=on,file={CODE}",
        "-drive", f"if=pflash,format=raw,file={varstore}",
        "-drive", f"id=cd0,if=none,media=cdrom,readonly=on,format=qcow2,file={overlay}",
        "-device", "ide-cd,drive=cd0,bus=ide.1,bootindex=2",
        "-drive", f"id=nv0,if=none,format=raw,file={nvme}",
        "-device", "nvme,drive=nv0,serial=bench0,bootindex=1",
        "-display", "none", "-vga", "std", "-net", "none",
        "-serial", f"file:{serial}", "-qmp", f"unix:{sock},server=on,wait=off"])
    try:
        time.sleep(60)
        first = started(serial)
        qmp(sock, {"execute": "screendump", "arguments": {
            "filename": str(work / "first-boot.png"), "format": "png"}})
        qmp(sock, {"execute": "system_reset"})
        time.sleep(30)
        after = started(serial)[len(first):]
    finally:
        qemu.terminate()
        qemu.wait()
    print("first boot started:", first)
    print("after reset started:", after)
    ok = (bool(first) and "Sata(0x1,0xFFFF,0x0)" in first[0]
          and bool(after) and "NVMe(" in after[0])
    print("OK" if ok else "FAIL",
          "- first boot = the medium via BootNext, then the disk")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) != 3 or shutil.which(QEMU) is None:
        print(__doc__)
        sys.exit(2)
    sys.exit(main())
