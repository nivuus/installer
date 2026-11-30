#!/usr/bin/env python3
"""Every varstore the package writes carries Microsoft's current Secure Boot keys.

Incident 2026-11-30 (C7 rebuild, disk_mode=rebuild): the fresh varstore,
copied from Debian's OVMF_VARS_4M.ms.fd, held only the 2011 Microsoft keys.
The rebuild keeps the ESP, whose boot manager Windows Update had moved to
its "Windows UEFI CA 2023"-signed build, and OVMF refused it silently: the
console could not boot its own disk after Setup's first reboot.

The pieces that run python3-virt-firmware on the real OVMF template run when
both exist and say so when they do not (same convention as
test_console_boot_once.py).
"""
import hashlib
import os
import shutil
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


def check_raises(label, exc_type, fn, says=None):
    try:
        fn()
    except exc_type as exc:
        if says is not None and says not in str(exc):
            failures.append(f"{label}: message {str(exc)!r} lacks {says!r}")
        return
    except Exception as exc:  # noqa: BLE001 - a bare traceback is the failure
        failures.append(f"{label}: raised {type(exc).__name__} instead of "
                        f"{exc_type.__name__}")
        return
    failures.append(f"{label}: raised nothing")


try:
    import boot_once  # noqa: E402
    import secureboot_keys as keys  # noqa: E402
except ImportError as exc:
    print(f"FAIL (1)\n  - the varstore modules are missing: {exc}")
    sys.exit(1)

# --- the vendored objects are the pinned ones ------------------------------ #
for var, name, sha256 in keys.ADDED_CERTS + (("dbx",) + keys.DBX_UPDATE,):
    path = keys.ASSETS / name
    check(f"{name} is vendored with its pinned sha256",
          hashlib.sha256(path.read_bytes()).hexdigest() if path.exists()
          else None, sha256)
check("the 2023 KEK, both 2023 db CAs and the option ROM CA are enrolled",
      sorted((var, name) for var, name, _ in keys.ADDED_CERTS),
      [("KEK", "microsoft_corporation_kek_2k_ca_2023.der"),
       ("db", "microsoft_option_rom_uefi_ca_2023.der"),
       ("db", "microsoft_uefi_ca_2023.der"),
       ("db", "windows_uefi_ca_2023.der")])

# --- the real library on the real Debian template -------------------------- #
TEMPLATE = "/usr/share/OVMF/OVMF_VARS_4M.ms.fd"
BLANK = "/usr/share/OVMF/OVMF_VARS_4M.fd"     # no key enrolled at all
# PciRoot(0x0)/Pci(0x1F,0x2)/Sata(0x1,0xFFFF,0x0)
DEVICE_PATH = bytes.fromhex("02010c00d041030a00000000"
                            "01010600021f"
                            "03120a000100ffff0000"
                            "7fff0400")
try:
    from virt.firmware.varstore import edk2  # noqa: E402
except ImportError:
    edk2 = None

if edk2 is None or not os.path.exists(TEMPLATE):
    skipped.append("virt-firmware or the OVMF template absent: no varstore "
                   "keyed for real")
else:
    before = edk2.Edk2VarStore(TEMPLATE).get_varlist()
    every_kek = {fp for var, _, fp in keys.TEMPLATE_CERTS + keys.ADDED_CERTS
                 if var == "KEK"}
    every_db = {fp for var, _, fp in keys.TEMPLATE_CERTS + keys.ADDED_CERTS
                if var == "db"}
    with tempfile.TemporaryDirectory() as tmp:
        # The incident's own path first: the install domain's varstore.
        armed = os.path.join(tmp, "armed.fd")
        boot_once.seed_varstore(TEMPLATE, armed, DEVICE_PATH)
        varlist = edk2.Edk2VarStore(armed).get_varlist()
        check("the install varstore trusts the 2023 CAs (db)",
              keys.x509_fingerprints(varlist, "db"), every_db)
        check("the install varstore carries the 2023 KEK",
              every_kek <= keys.x509_fingerprints(varlist, "KEK"), True)
        check("the install varstore still names Boot0099 in BootNext",
              bytes(varlist["BootNext"].data), b"\x99\x00")
        if failures:    # the keys-only path below cannot run without it
            print(f"FAIL ({len(failures)})")
            for item in failures:
                print(f"  - {item}")
            sys.exit(1)

        dest = os.path.join(tmp, "Windows_VARS.fd")
        boot_once.seed_varstore(TEMPLATE, dest)
        after = edk2.Edk2VarStore(dest).get_varlist()
        check("KEK = the 2011 KEK kept + the 2023 KEK + the template's own",
              every_kek <= keys.x509_fingerprints(after, "KEK"), True)
        check("KEK grew by exactly one certificate",
              len(keys.x509_fingerprints(after, "KEK")),
              len(keys.x509_fingerprints(before, "KEK")) + 1)
        check("db = the two 2011 CAs + the three 2023 CAs, nothing else",
              keys.x509_fingerprints(after, "db"), every_db)
        check("the PK is the template's, untouched",
              bytes(after["PK"].data), bytes(before["PK"].data))
        check("Secure Boot stays enabled",
              bytes(after["SecureBootEnable"].data), b"\x01")
        check(f"dbx carries Microsoft's {keys.DBX_HASHES} revocations",
              len(keys.sha256_hashes(after, "dbx")), keys.DBX_HASHES)
        check("a keys-only varstore arms no one-shot boot",
              (after.get("BootNext"), after.get("Boot0099")), (None, None))
        check("the keyed varstore is 0600 like libvirt's",
              oct(os.stat(dest).st_mode & 0o777), "0o600")

        again = edk2.Edk2VarStore(dest).get_varlist()
        keys.enroll_current_keys(again)
        check("enrolling twice duplicates nothing",
              (len(keys.x509_fingerprints(again, "KEK")),
               len(keys.x509_fingerprints(again, "db"))),
              (len(keys.x509_fingerprints(after, "KEK")), len(every_db)))

        # A tampered vendored object refuses the whole varstore.
        tampered = Path(tmp, "assets")
        shutil.copytree(keys.ASSETS, tampered)
        der = tampered / "windows_uefi_ca_2023.der"
        der.write_bytes(der.read_bytes()[:-1] + b"\x00")
        saved = keys.ASSETS
        keys.enroll_current_keys.__defaults__ = (tampered,)
        try:
            refused = os.path.join(tmp, "refused.fd")
            check_raises("a vendored certificate off its pin is refused",
                         boot_once.BootOnceError,
                         lambda: boot_once.seed_varstore(TEMPLATE, refused),
                         says="windows_uefi_ca_2023.der has sha256")
            check("nothing is written when the keys are refused",
                  os.path.exists(refused), False)
        finally:
            keys.enroll_current_keys.__defaults__ = (saved,)

    if os.path.exists(BLANK):
        with tempfile.TemporaryDirectory() as tmp:
            check_raises("a template without the 2011 keys is refused by name",
                         boot_once.BootOnceError,
                         lambda: boot_once.seed_varstore(
                             BLANK, os.path.join(tmp, "V.fd")),
                         says="Microsoft Windows Production PCA 2011")
    else:
        skipped.append(f"{BLANK} absent: keyless template not exercised")

# --- domain.py keys every varstore it lets libvirt start from -------------- #
try:
    import domain  # noqa: E402
except ImportError as exc:      # jinja2 absent: the template suites say so
    domain = None
    skipped.append(f"domain.py not importable ({exc})")
if domain is not None:
    seeded, armed = [], []
    saved_seed, saved_arm = domain.seed_varstore, domain.arm_first_boot
    domain.seed_varstore = lambda *a: seeded.append(a)
    domain.arm_first_boot = lambda medium, **kw: armed.append(medium)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp, "Windows_VARS.fd")
            existing.write_bytes(b"the console's own varstore")
            domain.key_fresh_varstore(None, nvram_path=str(existing),
                                      template="/t.fd")
            check("steady-state redefine (--keyed-varstore): the existing "
                  "varstore is never rewritten",
                  (seeded, existing.read_bytes()),
                  ([], b"the console's own varstore"))

            absent = os.path.join(tmp, "absent.fd")
            domain.key_fresh_varstore(None, nvram_path=absent,
                                      template="/t.fd")
            check("a media-less define with no varstore writes a keyed one "
                  "with no boot entry",
                  seeded, [("/t.fd", absent)])

            seeded.clear()
            domain.key_fresh_varstore("/m.qcow2", nvram_path=absent,
                                      template="/t.fd")
            check("the install define arms the one-shot boot (keyed there)",
                  (armed, seeded), (["/m.qcow2"], []))
    finally:
        domain.seed_varstore, domain.arm_first_boot = saved_seed, saved_arm

for note in skipped:
    print(f"SKIP - {note}")
if failures:
    print(f"FAIL ({len(failures)})")
    for item in failures:
        print(f"  - {item}")
    sys.exit(1)
print("OK - every varstore the package writes carries the 2023 Microsoft keys")
