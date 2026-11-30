#!/usr/bin/env python3
"""The install medium boots once, with no keypress, and never again.

Incident 2026-11-30 (C7 rebuild on the production console): the `start` step's
twelve timed KEY_ENTER missed the LTSC medium's "Press any key to boot from CD
or DVD" prompt; OVMF fell back to its setup UI and the remaining ENTERs opened
its language menu. The fix removes the keystroke instead of timing it better:

  * boot_medium.py builds a qcow2 overlay of the medium whose UEFI El Torito
    image is Microsoft's efisys_noprompt.bin (no prompt at all);
  * the template boots the NVMe first and that medium second;
  * guest/domain.py seeds the fresh varstore with Boot0099 -> the medium and
    BootNext = 0x0099, so the FIRST boot - and only it - takes the medium.

What only real hardware proves is out of reach here (see the bench note in
docs/claude/console-activate-lessons.md). The pieces that run real tools -
qemu-img/qemu-io on a synthetic ISO, python3-virt-firmware on the real OVMF
template - run when those tools exist and say so when they do not.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(HERE)
sys.path.insert(0, CONSOLE)
sys.path.insert(0, os.path.join(CONSOLE, "guest"))

failures = []
skipped = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


def check_raises(label, exc_type, fn):
    try:
        fn()
    except exc_type:
        return
    except Exception as exc:  # noqa: BLE001 - a bare traceback is the failure
        failures.append(f"{label}: raised {type(exc).__name__} instead of "
                        f"{exc_type.__name__}")
        return
    failures.append(f"{label}: raised nothing")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


try:
    el_torito = load("el_torito", os.path.join(CONSOLE, "el_torito.py"))
    boot_medium = load("boot_medium", os.path.join(CONSOLE, "boot_medium.py"))
    boot_once = load("boot_once", os.path.join(CONSOLE, "guest", "boot_once.py"))
    import guest_steps as steps  # noqa: E402
except (ImportError, FileNotFoundError) as exc:
    print(f"FAIL (1)\n  - the boot-once modules are missing: {exc}")
    sys.exit(1)

SECTOR = 2048
# Same size as the real pair (1474560 B, measured), NON-uniform content so a
# shifted or repeated write cannot read back as correct.
PROMPT = bytes((i * 7 + i // 2048) & 0xFF for i in range(1474560))
NOPROMPT = bytes((i * 13 + 5 + i // 4096) & 0xFF for i in range(1474560))
EFI_LBA = 536                    # where the LTSC medium has it (xorriso report)


def catalog_sector(efi_lba, platform=0xEF, bootable=0x88, final=0x91):
    validation = bytearray(32)
    validation[0] = 1
    validation[30:32] = b"\x55\xaa"
    total = sum(int.from_bytes(validation[i:i + 2], "little")
                for i in range(0, 32, 2))
    validation[28:30] = ((-total) & 0xFFFF).to_bytes(2, "little")
    initial = bytearray(32)
    initial[0] = 0x88
    initial[6:8] = (4).to_bytes(2, "little")
    initial[8:12] = (534).to_bytes(4, "little")
    header = bytearray(32)
    header[0] = final
    header[1] = platform
    header[2:4] = (1).to_bytes(2, "little")
    entry = bytearray(32)
    entry[0] = bootable
    entry[6:8] = (1).to_bytes(2, "little")      # the medium's useless count
    entry[8:12] = efi_lba.to_bytes(4, "little")
    return bytes(validation + initial + header + entry).ljust(SECTOR, b"\0")


def synthetic_iso(path, *, efi_lba=EFI_LBA, image=PROMPT, catalog=None):
    """An ISO with exactly what the code reads: the boot record, the
    catalog, and the boot image where the catalog says."""
    size = efi_lba * SECTOR + len(image) + 4 * SECTOR
    data = bytearray(b"\xAB" * size)
    record = bytearray(SECTOR)
    record[0] = 0
    record[1:6] = b"CD001"
    record[6] = 1
    record[7:7 + 23] = b"EL TORITO SPECIFICATION"
    record[0x47:0x4B] = (22).to_bytes(4, "little")
    data[17 * SECTOR:18 * SECTOR] = record
    data[22 * SECTOR:23 * SECTOR] = catalog or catalog_sector(efi_lba)
    data[efi_lba * SECTOR:efi_lba * SECTOR + len(image)] = image
    Path(path).write_bytes(bytes(data))
    return bytes(data)


def fake_extract(member_bytes):
    def extract(iso, member):
        return member_bytes[member]
    return extract


IMAGES = {boot_medium.PROMPT_IMAGE: PROMPT, boot_medium.NOPROMPT_IMAGE: NOPROMPT}

# --- el_torito: the UEFI entry, and nothing it cannot vouch for ------------ #
with tempfile.TemporaryDirectory() as tmp:
    iso = os.path.join(tmp, "m.iso")
    synthetic_iso(iso)
    check("the UEFI El Torito image is found where the catalog says",
          el_torito.uefi_boot_image_lba(iso), EFI_LBA)
    synthetic_iso(iso, catalog=catalog_sector(EFI_LBA, platform=0x00))
    check_raises("a catalog with no UEFI entry is refused",
                 el_torito.ElToritoError,
                 lambda: el_torito.uefi_boot_image_lba(iso))
    bad = bytearray(catalog_sector(EFI_LBA))
    bad[28] ^= 0xFF
    synthetic_iso(iso, catalog=bytes(bad))
    check_raises("a catalog failing its checksum is refused",
                 el_torito.ElToritoError,
                 lambda: el_torito.uefi_boot_image_lba(iso))
    Path(iso).write_bytes(b"\0" * 40 * SECTOR)
    check_raises("an image with no boot record is refused",
                 el_torito.ElToritoError,
                 lambda: el_torito.uefi_boot_image_lba(iso))


# --- boot_medium: what it would run, and what it refuses ------------------- #
class Recorder:
    """Records argv; creates the overlay file qemu-img would create."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, **_kwargs):
        self.calls.append(list(argv))
        if argv[0] == "qemu-img":
            Path(argv[-1]).write_bytes(b"qcow2")


with tempfile.TemporaryDirectory() as tmp:
    iso = os.path.join(tmp, "windows-source.iso")
    synthetic_iso(iso)
    overlay = boot_medium.boot_medium_path(tmp)
    extract = fake_extract(IMAGES)
    check("no overlay yet: not current",
          boot_medium.boot_medium_current(iso, overlay, extract), False)
    rec = Recorder()
    boot_medium.build_boot_medium(iso, overlay, runner=rec, extract=extract)
    check("two commands: qemu-img create, then qemu-io write",
          [c[0] for c in rec.calls], ["qemu-img", "qemu-io"])
    create, write = rec.calls
    check("the overlay is qcow2 over the RAW medium copy",
          create[create.index("-f") + 1:create.index("-f") + 2]
          + create[create.index("-F") + 1:create.index("-F") + 2]
          + create[create.index("-b") + 1:create.index("-b") + 2],
          ["qcow2", "raw", str(Path(iso).resolve())])
    script = write[write.index("-c") + 1].split()
    check("the write lands exactly on the El Torito UEFI image",
          script[-2:], [str(EFI_LBA * SECTOR), str(len(NOPROMPT))])
    check("the overlay is in place and current",
          (overlay.is_file(),
           boot_medium.boot_medium_current(iso, overlay, extract)), (True, True))
    check("the temporary image file is gone",
          sorted(p.name for p in Path(tmp).iterdir()),
          sorted(["windows-source.iso", overlay.name,
                  boot_medium.stamp_path(overlay).name]))
    os.truncate(iso, os.path.getsize(iso) + SECTOR)
    check("another medium (other size) makes the overlay stale",
          boot_medium.boot_medium_current(iso, overlay, extract), False)

with tempfile.TemporaryDirectory() as tmp:
    iso = os.path.join(tmp, "windows-source.iso")
    synthetic_iso(iso, image=b"X" * len(PROMPT))
    check_raises("a region that is not efisys.bin is refused, never patched",
                 steps.GuestBuildError,
                 lambda: boot_medium.build_boot_medium(
                     iso, boot_medium.boot_medium_path(tmp), runner=Recorder(),
                     extract=fake_extract(IMAGES)))
    synthetic_iso(iso)
    check_raises("images of different sizes are refused",
                 steps.GuestBuildError,
                 lambda: boot_medium.build_boot_medium(
                     iso, boot_medium.boot_medium_path(tmp), runner=Recorder(),
                     extract=fake_extract({**IMAGES,
                                           boot_medium.NOPROMPT_IMAGE: b"N"})))
    check("and a refusal leaves no overlay behind",
          boot_medium.boot_medium_path(tmp).exists(), False)

# A missing 7z is a named refusal, never a traceback.
_saved_path = os.environ.get("PATH", "")
os.environ["PATH"] = "/nonexistent"
try:
    check_raises("a missing 7z binary is a GuestBuildError",
                 steps.GuestBuildError,
                 lambda: boot_medium.extract_with_7z("/m.iso", "x"))
finally:
    os.environ["PATH"] = _saved_path

# The REAL tools, when present: the overlay, read back raw, is the medium with
# that one region swapped - and nothing else.
if shutil.which("qemu-img") and shutil.which("qemu-io"):
    with tempfile.TemporaryDirectory() as tmp:
        iso = os.path.join(tmp, "windows-source.iso")
        source = synthetic_iso(iso)
        overlay = boot_medium.boot_medium_path(tmp)
        boot_medium.build_boot_medium(
            iso, overlay, runner=lambda argv, **k: subprocess.run(argv, check=True),
            extract=fake_extract(IMAGES))
        raw = os.path.join(tmp, "readback.raw")
        subprocess.run(["qemu-img", "convert", "-f", "qcow2", "-O", "raw",
                        str(overlay), raw], check=True)
        got = Path(raw).read_bytes()
        start, end = EFI_LBA * SECTOR, EFI_LBA * SECTOR + len(NOPROMPT)
        check("real qemu-io: the region is now the no-prompt image",
              got[start:end] == NOPROMPT, True)
        check("real qemu-io: every other byte is the medium's",
              (got[:start] == source[:start], got[end:] == source[end:]),
              (True, True))
else:
    skipped.append("qemu-img/qemu-io absent: overlay not built for real")


# --- boot_once: the device path comes from what libvirt assigned ----------- #
MEDIUM = "/var/lib/nivuus/guest/windows-boot.qcow2"
# The two relevant pieces of `virsh dumpxml --inactive Windows`, as measured on
# the production host 2026-11-30 (the medium was then the raw copy).
DEFINED = f"""<domain><devices>
  <disk type='file' device='cdrom'><driver name='qemu' type='qcow2'/>
    <source file='{MEDIUM}'/><target dev='sdb' bus='sata'/><readonly/>
    <boot order='2'/>
    <address type='drive' controller='0' bus='0' target='0' unit='1'/></disk>
  <disk type='file' device='cdrom'><driver name='qemu' type='raw'/>
    <source file='/var/lib/nivuus/guest/nivuus-unattend.iso'/>
    <target dev='sdc' bus='sata'/><readonly/>
    <address type='drive' controller='0' bus='0' target='0' unit='2'/></disk>
  <controller type='sata' index='0'>
    <address type='pci' domain='0x0000' bus='0x00' slot='0x1f' function='0x2'/>
  </controller>
</devices></domain>"""
# PciRoot(0x0)/Pci(0x1F,0x2)/Sata(0x1,0xFFFF,0x0): the bytes the bench seeded
# and OVMF booted (serial: "BdsDxe: starting Boot0099 ... Sata(0x1,0xFFFF,0x0)").
BENCH_PATH = bytes.fromhex(
    "02010c00d041030a00000000" "01010600021f" "03120a000100ffff0000" "7fff0400")
check("the device path of the medium is the one OVMF booted on the bench",
      boot_once.medium_device_path(DEFINED, MEDIUM).hex(), BENCH_PATH.hex())
check_raises("a medium the domain does not carry is refused",
             boot_once.BootOnceError,
             lambda: boot_once.medium_device_path(DEFINED, "/other.qcow2"))
check_raises("a SATA controller off the root bus is refused",
             boot_once.BootOnceError,
             lambda: boot_once.medium_device_path(
                 DEFINED.replace("bus='0x00' slot='0x1f'", "bus='0x02' slot='0x1f'"),
                 MEDIUM))
check_raises("a domain with no address assigned is refused",
             boot_once.BootOnceError,
             lambda: boot_once.medium_device_path(
                 DEFINED.replace("<address type='drive' controller='0' bus='0' "
                                 "target='0' unit='1'/>", ""), MEDIUM))

# The real varstore library on the real OVMF template, when both are there.
TEMPLATE = "/usr/share/OVMF/OVMF_VARS_4M.ms.fd"
try:
    from virt.firmware.varstore import edk2  # noqa: E402
except ImportError:
    edk2 = None
if edk2 is not None and os.path.exists(TEMPLATE):
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "Windows_VARS.fd")
        boot_once.seed_varstore(TEMPLATE, dest, BENCH_PATH)
        varlist = edk2.Edk2VarStore(dest).get_varlist()
        next_var = varlist.get("BootNext")
        check("BootNext names Boot0099",
              bytes(next_var.data) if next_var else None, b"\x99\x00")
        entry = varlist.get("Boot0099")
        check("Boot0099 carries the medium's device path",
              entry is not None and BENCH_PATH in bytes(entry.data), True)
        check("the Secure Boot keys of the template are kept",
              all(varlist.get(n) is not None for n in ("PK", "KEK", "db")),
              True)
        check("the seeded varstore is 0600 like libvirt's",
              oct(os.stat(dest).st_mode & 0o777), "0o600")
        check("no partial file is left behind", os.listdir(tmp),
              ["Windows_VARS.fd"])
else:
    skipped.append("virt-firmware or the OVMF template absent: varstore not "
                   "seeded for real")

with tempfile.TemporaryDirectory() as tmp:
    check_raises("an unreadable varstore template is a BootOnceError",
                 boot_once.BootOnceError,
                 lambda: boot_once.seed_varstore(os.path.join(tmp, "absent.fd"),
                                                 os.path.join(tmp, "V.fd"),
                                                 BENCH_PATH))

# --- domain.py arms the first boot right after define ---------------------- #
try:
    import domain  # noqa: E402
except ImportError as exc:      # jinja2 absent: the template suites say so
    domain = None
    skipped.append(f"domain.py not importable ({exc})")
if domain is not None:
    class Proc:
        def __init__(self, rc, out="", err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    seeded = []
    saved = domain.seed_varstore
    domain.seed_varstore = lambda t, d, p: seeded.append((t, d, p))
    try:
        domain.arm_first_boot(MEDIUM, nvram_path="/n/V.fd",
                              virsh=lambda *a: Proc(0, DEFINED))
        check("arm_first_boot seeds the template into the domain's varstore "
              "with the medium's path",
              seeded, [(domain.NVRAM_TEMPLATE, "/n/V.fd", BENCH_PATH)])
        check_raises("an unreadable domain is refused, nothing seeded",
                     domain.DomainError,
                     lambda: domain.arm_first_boot(
                         MEDIUM, virsh=lambda *a: Proc(1, "", "gone")))
    finally:
        domain.seed_varstore = saved
    check("guest_domain_step's NVRAM_PATH is domain.py's",
          steps.NVRAM_PATH, domain.NVRAM_PATH)


# --- the steps: no keystroke ever; the install shape needs its varstore ---- #
class FakeVirsh:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, *args):
        self.calls.append(list(args))
        rc, out = self.answers.get(args[0], (1, ""))
        return subprocess.CompletedProcess(list(args), rc, out, "")


ANSWERS = {"dedicated_nvme": "/dev/nvme1n1", "windows_iso": "/media/ltsc.iso",
           "ltsc_key": "K", "admin_password": "A", "apollo_password": "P",
           "retro": False, "disk_mode": "rebuild", "target_disk_verified": True}


def plan(tmp, virsh, varstore, runner=None):
    return {s.name: s for s in steps.plan_steps(
        dict(ANSWERS, guest_workdir=tmp), {}, tmp, virsh=virsh,
        runner=runner or (lambda argv, **k: None),
        size_of=lambda d: 2000 * 1024 ** 3,
        pci_address_of=lambda d: "0000:03:00.0",
        qemu_owner=lambda: (0, 0), chown=lambda *a: None,
        definition_on_disk=lambda: False, varstore_exists=lambda: varstore,
        extract=fake_extract(IMAGES))}


def install_xml(tmp):
    return ("<domain><devices>"
            f"<disk device='cdrom'><source file='{steps.boot_medium_path(tmp)}'/></disk>"
            f"<disk device='cdrom'><source file='{os.path.join(tmp, 'nivuus-unattend.iso')}'/></disk>"
            "<hostdev mode='subsystem' type='pci'><source>"
            "<address domain='0x0000' bus='0x03' slot='0x00' function='0x0'/>"
            "</source></hostdev></devices></domain>")


with tempfile.TemporaryDirectory() as tmp:
    names = list(plan(tmp, FakeVirsh({}), False))
    check("the medium step runs right before define",
          names[names.index("define") - 1], "medium")
    virsh = FakeVirsh({"dumpxml": (0, install_xml(tmp)),
                       "domstate": (0, "shut off\n")})
    check("install shape WITHOUT its varstore: define is not done (the "
          "one-shot boot was never armed)",
          plan(tmp, virsh, False)["define"].already_done(), False)
    check("install shape WITH its varstore: define is done",
          plan(tmp, virsh, True)["define"].already_done(), True)
    launched = []
    plan(tmp, virsh, True, runner=lambda argv, **k: launched.append(argv))["start"].run()
    check("start launches virsh start on a shut-off install domain",
          launched, [["virsh", "start", "Windows"]])
    check("and never sends a single key",
          [c for c in virsh.calls if c[0] == "send-key"], [])
    up = FakeVirsh({"dumpxml": (0, install_xml(tmp)), "domstate": (0, "running\n")})
    launched = []
    plan(tmp, up, True, runner=lambda argv, **k: launched.append(argv))["start"].run()
    check("an already running domain is left alone", launched, [])
    check("the boot-key assist is gone for good",
          [n for n in ("send_boot_keys", "BOOT_KEY_ATTEMPTS") if hasattr(steps, n)],
          [])

with tempfile.TemporaryDirectory() as tmp:
    iso = steps.windows_media_path(tmp)
    synthetic_iso(iso)
    chowned = []
    st = {s.name: s for s in steps.plan_steps(
        dict(ANSWERS, guest_workdir=tmp), {}, tmp, virsh=FakeVirsh({}),
        runner=Recorder(), size_of=lambda d: 2000 * 1024 ** 3,
        pci_address_of=lambda d: "0000:03:00.0",
        qemu_owner=lambda: (64055, 64055),
        chown=lambda p, u, g: chowned.append(p),
        definition_on_disk=lambda: False, varstore_exists=lambda: False,
        extract=fake_extract(IMAGES))}
    check("medium is not done before it ran", st["medium"].already_done(), False)
    st["medium"].run()
    check("medium is done after it ran", st["medium"].already_done(), True)
    check("and the overlay is handed to qemu each time",
          chowned, [str(steps.boot_medium_path(tmp))] * 2)

# A provisioned console (media-less domain, right disk) needs no overlay: its
# re-activation must neither read the 5 GB copy nor depend on 7z/qemu-io.
with tempfile.TemporaryDirectory() as tmp:
    regime = ("<domain><devices><hostdev mode='subsystem' type='pci'><source>"
              "<address domain='0x0000' bus='0x03' slot='0x00' function='0x0'/>"
              "</source></hostdev></devices></domain>")

    def no_extract(iso, member):
        raise AssertionError("the medium was read on a provisioned console")
    st = {s.name: s for s in steps.plan_steps(
        dict(ANSWERS, guest_workdir=tmp), {}, tmp,
        virsh=FakeVirsh({"dumpxml": (0, regime), "domstate": (0, "shut off\n")}),
        runner=Recorder(), size_of=lambda d: 2000 * 1024 ** 3,
        pci_address_of=lambda d: "0000:03:00.0",
        qemu_owner=lambda: (0, 0), chown=lambda *a: None,
        definition_on_disk=lambda: False, varstore_exists=lambda: True,
        extract=no_extract)}
    try:
        done = st["medium"].already_done()
    except AssertionError as exc:
        done = str(exc)
    check("a provisioned console skips the medium step without reading it",
          done, True)

# --- the manifest carries the three tools ---------------------------------- #
manifest = Path(CONSOLE, "nivuus-package.yaml").read_text().splitlines()
for package in ("7zip", "qemu-utils", "python3-virt-firmware"):
    check(f"the manifest installs {package}",
          any(line.strip() == f"- {package}" for line in manifest), True)

for note in skipped:
    print(f"SKIP - {note}")
if failures:
    print(f"FAIL ({len(failures)})")
    for item in failures:
        print(f"  - {item}")
    sys.exit(1)
print("OK - the medium boots once, with no keypress, and never again")
