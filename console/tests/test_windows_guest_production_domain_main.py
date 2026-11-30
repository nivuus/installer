#!/usr/bin/env python3
"""Tests for domain.py's command line (sub-project C): argv -> XML with the
install media, the guards `define` applies before touching libvirt, and
main() run for real on this machine's hardware. The rendered XML itself is
tested in test_windows_guest_production_domain.py.

Run: python3 console/tests/test_windows_guest_production_domain_main.py
"""
import contextlib
import io
import pathlib
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from production_domain_fixture import (  # noqa: E402
    GPU, NVME, REPO, check, check_raises, failures)

import domain  # noqa: E402
import hardware  # noqa: E402

# --- le cablage argv -> XML, medias compris ------------------------------ #
# main() n etait exerce qu en mode REGIME, et deux mutations passaient alors
# TOUTE la suite au vert (mesurees a la revue) :
#   * build_domain_xml() transmettant windows_iso aux DEUX medias - l invite
#     n a plus d autounattend.xml et Setup reste sur l ecran de langue,
#     indefiniment ;
#   * main() intervertissant les deux drapeaux - l ordre d amorcage atterrit
#     sur une ISO qui n est pas amorcable.
# Les deux vivent ENTRE argv et domain_xml(), segment que rien ne traversait.
# Le materiel est simule pour que ce controle vaille sur n importe quel
# constructeur ; tout le reste du chemin est reel, du parse des arguments au
# rendu du gabarit.
_orig_hw = {name: getattr(hardware, name) for name in
            ("list_gpus", "cpu_topology", "passthrough_nvme",
             "pci_slot_functions")}
_orig_uuid = domain.existing_uuid
try:
    hardware.list_gpus = lambda: [{"discrete": True, "slot": "0000:01:00.0"}]
    hardware.cpu_topology = lambda: {"performance_cpus": list(range(16)),
                                     "total_cpus": 24}
    hardware.passthrough_nvme = lambda: dict(NVME)
    hardware.pci_slot_functions = lambda slot: [dict(g) for g in GPU]
    domain.existing_uuid = lambda *a, **k: None

    def _main_xml(argv):
        """Run main() on this argv and return (rc, stdout)."""
        out, err = io.StringIO(), io.StringIO()
        saved = sys.argv
        sys.argv = argv
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = domain.main()
        finally:
            sys.argv = saved
        return rc, out.getvalue()

    _rc, _out = _main_xml(["domain.py", "xml",
                           "--windows-iso", "/m/officiel.iso",
                           "--unattend-iso", "/v/reponses.iso"])
    check("main() rend 0 avec les deux medias", _rc, 0)
    # Un XML absent doit produire un ECHEC NOMME, jamais une trace : une
    # mutation qui fait refuser main() (deux fois le meme media, par exemple)
    # laisse stdout vide, et un ET.fromstring("") nu tuerait tout le fichier
    # avant que la moindre ligne d echec ne soit imprimee.
    _mcd = []
    if _rc == 0 and _out.strip():
        _mcd = [d for d in ET.fromstring(_out).findall("devices/disk")
                if d.get("device") == "cdrom"]
    else:
        failures.append(
            f"argv -> XML : main() n a produit aucun XML exploitable (code "
            f"{_rc}), donc l appariement des medias n a pas pu etre verifie")
    # APPARIEMENT, pas presence : c est precisement ce que les deux mutations
    # cassent sans qu aucune assertion ensembliste ne bronche.
    check("argv -> XML : chaque media atterrit sur SON lecteur",
          {c.find("target").get("dev"): c.find("source").get("file")
           for c in _mcd},
          {"sdb": "/m/officiel.iso", "sdc": "/v/reponses.iso"})
    check("argv -> XML: two boot orders (NVMe 1, medium 2)",
          _out.count("<boot order="), 2)
    check("argv -> XML: the medium, not the answers, carries order 2",
          [(c.find("source").get("file"), c.find("boot").get("order"))
           for c in _mcd if c.find("boot") is not None],
          [("/m/officiel.iso", "2")])

    # Le meme main(), sans drapeau, rend le domaine de regime.
    _rc2, _out2 = _main_xml(["domain.py", "xml"])
    check("main() sans drapeau rend le domaine de regime", _rc2, 0)
    check("et ce domaine ne monte aucun cdrom", "cdrom" in _out2, False)

    # Les refus traversent main() en code 1, jamais en trace.
    check("main() refuse une paire incomplete",
          _main_xml(["domain.py", "xml", "--windows-iso", "/m/officiel.iso"])[0], 1)
    check("main() refuse deux fois le meme fichier",
          _main_xml(["domain.py", "xml", "--windows-iso", "/m/x.iso",
                     "--unattend-iso", "/m/x.iso"])[0], 1)
finally:
    for _name, _fn in _orig_hw.items():
        setattr(hardware, _name, _fn)
    domain.existing_uuid = _orig_uuid


# domain_in_listing() must correctly parse virsh list --all --name output
# and reject partial matches (a domain named "Windows-LTSC-test" must not
# satisfy a query for "Windows").
LISTING = "Windows\nWindows-LTSC-test\n\n"
check("existing domain is found", domain.domain_in_listing(LISTING, "Windows"), True)
check("absent domain is not found", domain.domain_in_listing(LISTING, "Absent"), False)
check("prefix is not a match", domain.domain_in_listing("Windows-LTSC-test\n", "Windows"), False)
check("empty listing", domain.domain_in_listing("", "Windows"), False)

# `define` must refuse an existing domain unless explicitly told to replace it:
# until the cutover, "Windows" is the owner's production VM.
check_raises(
    "define refuses an existing domain",
    domain.DomainError,
    lambda: domain.guard_replace(exists=True, replace=False),
)
check("define proceeds when replacing", domain.guard_replace(exists=True, replace=True), None)
check("define proceeds when absent", domain.guard_replace(exists=False, replace=False), None)

# `define` must also refuse when the target varstore file already exists:
# libvirt only populates <nvram> from its Secure Boot template on first
# creation, so reusing an existing (pre-Secure-Boot) varstore would silently
# boot the guest with Secure Boot disabled.
check_raises(
    "define refuses an existing varstore",
    domain.DomainError,
    lambda: domain.guard_fresh_varstore(exists=True),
)
check("define proceeds when varstore is absent",
      domain.guard_fresh_varstore(exists=False), None)

# keyed_varstore=True is the documented escape hatch for exactly one
# caller (guest-ready-watch.py's media-less redefinition once WinRM
# answers, see the guard's own docstring) - it must let an existing
# varstore through, without weakening the default (still refused above).
check("define proceeds when the caller asserts the varstore is its own",
      domain.guard_fresh_varstore(exists=True, keyed_varstore=True), None)
check_raises(
    "keyed_varstore defaults to False: an existing varstore is still refused",
    domain.DomainError,
    lambda: domain.guard_fresh_varstore(exists=True, keyed_varstore=False),
)

# Prove the test's own sys.path reaches console/hardware.py the same way
# domain.py's lazy `from hardware import HardwareError` does (Step 3) - this
# is what lets the assertion below reason about the exception domain.py
# raises for hardware mismatches without re-importing installer/. The class
# is defined in console/hw_probe.py and re-exported by console/hardware.py;
# what matters is that both resolve under console/, never installer/.
check("HardwareError vient bien de console/hardware.py",
      (pathlib.Path(hardware.__file__).resolve().parent,
       pathlib.Path(sys.modules[hardware.HardwareError.__module__].__file__)
       .resolve().parent),
      (REPO / "console", REPO / "console"))

# Everything above calls domain_xml() with explicit arguments and never
# touches hardware detection. This is the one assertion that actually calls
# main(), which is why phase 2a's wiring break stayed invisible for a whole
# phase: no suite reached it.
def _domain_main_xml():
    argv = sys.argv
    sys.argv = ["domain.py", "xml"]
    try:
        return domain.main()
    finally:
        sys.argv = argv


# Discrete-GPU vendors, by PCI vendor id: NVIDIA and AMD/ATI, the same two
# families parse_gpus() classifies as discrete. Intel (0x8086) is the iGPU
# driving the host display and is never a passthrough candidate.
_DISCRETE_GPU_VENDORS = {"0x10de", "0x1002", "0x1022"}
_PCI_DEVICES = "/sys/bus/pci/devices"


def _discrete_gpu_slots_from_sysfs() -> list[str]:
    """Discrete GPU addresses, read straight from sysfs.

    Deliberately NOT hardware.list_gpus(): the assertion below exists to
    catch a list_gpus() that stops seeing the GPU, and a probe sharing that
    code path would move in lockstep with the bug and keep the suite green.
    Measured while writing this: with list_gpus() mutated to scan only bus
    00:, a list_gpus()-based probe reported "no discrete GPU", declared the
    prerequisites unmet, and swallowed the very refusal it was meant to
    expose. sysfs answers the same question from an independent source -
    PCI class 0x03xxxx (display controller) plus the vendor id.
    """
    slots = []
    root = pathlib.Path(_PCI_DEVICES)
    if not root.is_dir():
        return slots
    for dev in sorted(root.iterdir()):
        try:
            klass = (dev / "class").read_text().strip()
            vendor = (dev / "vendor").read_text().strip()
        except OSError:
            continue
        if klass.startswith("0x03") and vendor.lower() in _DISCRETE_GPU_VENDORS:
            slots.append(dev.name)
    return slots


def _domain_prerequisites() -> tuple[bool, str]:
    """Does THIS machine carry everything build_domain_xml() requires?

    One discrete GPU (from sysfs, see above), its PCI slot functions, a
    passthrough NVMe and a readable CPU topology - the same four questions
    build_domain_xml() asks. Returns (met, why-not) so the caller can tell
    "this builder has no gaming hardware" - a legitimate refusal - apart
    from "the wiring is broken", which returns the very same code 1.
    """
    slots = _discrete_gpu_slots_from_sysfs()
    if len(slots) != 1:
        return False, f"discrete GPUs in sysfs: {slots}"
    try:
        if not hardware.pci_slot_functions(slots[0]):
            return False, f"no PCI function under slot {slots[0]}"
        hardware.passthrough_nvme()
        hardware.cpu_topology()
    except hardware.HardwareError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    return True, ""


# main() must now reach hardware detection instead of dying at import. Catch
# WIDE here on purpose, then decide: a signature drift in any of the five
# console/hardware.py entry points build_domain_xml() calls (list_gpus,
# cpu_topology, passthrough_nvme, pci_slot_functions, HardwareError itself)
# raises a TypeError, not an ImportError/AttributeError - and a signature
# drift is exactly the kind of wiring break this split is most exposed to.
# A narrow except that only watches Import/AttributeError would let a
# TypeError crash this whole file with a raw traceback instead of a named
# failure line - the one thing this test exists to avoid, on the failure
# mode it is most likely to hit. So: catch broadly, then classify. A
# HardwareError (or a DomainError, if main() is ever changed to let one
# through - today it is not, both are caught inside main()'s own
# try/except and turned into return code 1, so this branch is currently
# unreachable but kept as the documented, deliberate exception for a
# legitimate refusal) means the wiring works and this particular machine's
# hardware does not match what build_domain_xml() wants - a real, expected
# outcome, not a bug. Anything else is a wiring break and must fail loud,
# named by type and message, not swallowed into a bare traceback.
_stdout = io.StringIO()
try:
    with contextlib.redirect_stdout(_stdout):
        _rc = _domain_main_xml()
except (domain.DomainError, hardware.HardwareError) as exc:
    print("main() a refuse pour une raison materielle legitime: "
          f"{type(exc).__name__}: {exc}")
except Exception as exc:  # noqa: BLE001
    failures.append(
        f"main() ne casse plus au cablage: raised {type(exc).__name__}: {exc}"
    )
else:
    # Tolerating rc=1 unconditionally would accept a genuine wiring break:
    # main() turns HardwareError/DomainError into return code 1, so a broken
    # list_gpus() that reports no discrete GPU exits 1 with "found []" and
    # nothing goes red. Measured, not assumed. So the tolerance is made
    # CONDITIONAL on what this machine actually carries: ask console/
    # hardware.py the same questions build_domain_xml() asks it, and if they
    # all answer, rc MUST be 0. Nothing here asserts a value specific to this
    # host - the prerequisites are re-detected at run time, so the suite stays
    # correct on a builder with no discrete GPU and no spare NVMe.
    _met, _why = _domain_prerequisites()
    if _met:
        check("main() rend 0 sur une machine qui remplit ses prerequis materiels",
              _rc, 0)
    else:
        check("main() ne casse plus au cablage (code de retour connu)",
              _rc in (0, 1), True)
    if _rc == 0:
        print("main() a produit du XML reel sur ce matos "
              f"({len(_stdout.getvalue())} caracteres)")
    else:
        print("main() a rendu 1: "
              + (_why or "alors que ce materiel remplit les prerequis"))

if failures:
    print(f"FAIL ({len(failures)})")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK - domain.py command-line checks passed")
