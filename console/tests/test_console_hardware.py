#!/usr/bin/env python3
"""Tests for what console/hardware.py reads of the machine: PCI functions,
GPUs, CPU topology and the isolation plan derived from it, host SMBIOS.

The parsers are pure: they take captured `lspci` text, or a fake DMI tree
built in a temp dir. So these tests run anywhere and do not depend on the
machine they execute on (cpu_topology() reads the real sysfs, and is checked
for shape and consistency only). The NVMe and block-device helpers are in
test_console_hardware_nvme.py.

Run: python3 console/tests/test_console_hardware.py
"""
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from hardware_fixture import LSPCI, check, check_raises, failures  # noqa: E402

import hardware  # noqa: E402

fns = hardware.parse_pci_functions(LSPCI, "01:00.0")
check("two functions in the GPU slot", len(fns), 2)
check("first function address", fns[0]["address"], "0000:01:00.0")
check("first function id", fns[0]["id"], "10de:2786")
check("first function number", fns[0]["function"], "0x0")
check("second function number", fns[1]["function"], "0x1")
check("bus is hex-prefixed", fns[0]["bus"], "0x01")
check("slot is hex-prefixed", fns[0]["slot"], "0x00")
check("domain is hex-prefixed", fns[0]["domain"], "0x0000")

# A fully-qualified slot must behave identically to a short one: callers get
# the address from either form depending on which lspci flags they used.
check(
    "qualified slot matches short slot",
    hardware.parse_pci_functions(LSPCI, "0000:01:00.0"),
    fns,
)

check("unknown slot yields nothing", hardware.parse_pci_functions(LSPCI, "09:00.0"), [])
check("empty input yields nothing", hardware.parse_pci_functions("", "01:00.0"), [])

# --- list_gpus/cpu_topology : ce que domain.py appelle apres le reboot ---- #
# domain.py calls these two directly, and it runs after the reboot on a host
# where installer/ may never have existed. They are copied, not imported:
# console/ importing installer/ is what this whole split exists to prevent.
check("console.hardware expose list_gpus",
      callable(getattr(hardware, "list_gpus", None)), True)
check("console.hardware expose cpu_topology",
      callable(getattr(hardware, "cpu_topology", None)), True)

# Parsing is what can be tested without hardware; detection itself cannot.
# Feed the parser the same shape `lspci -nn` produces. The first two lines
# are captured verbatim from the Nivuus host on 2026-08-27
# (`lspci -nn | grep -iE 'vga|3d|display'`) - it has exactly the targeted
# layout: an Intel iGPU plus a discrete NVIDIA. This host has no class-[0302]
# "3D controller" card (a compute/second GPU, exactly what a passthrough
# console can meet), so the third line is not captured here - it is built in
# the real `lspci -nn` shape around the well-known real device id 10de:102d
# (NVIDIA GK210GL "Tesla K80", confirmed present in this machine's own
# /usr/share/misc/pci.ids), not invented text.
SAMPLE_LSPCI_VGA = """\
00:02.0 VGA compatible controller [0300]: Intel Corporation AlderLake-S GT1 [8086:4680] (rev 0c)
01:00.0 VGA compatible controller [0300]: NVIDIA Corporation AD104 [GeForce RTX 4070] [10de:2786] (rev a1)
02:00.0 3D controller [0302]: NVIDIA Corporation GK210GL [Tesla K80] [10de:102d] (rev a1)
"""

gpus = hardware.parse_gpus(SAMPLE_LSPCI_VGA)
check("un GPU discret est reconnu", [g["slot"] for g in gpus if g["discrete"]],
      ["01:00.0", "02:00.0"])
check("l iGPU n est pas discret", [g["discrete"] for g in gpus if g["slot"] == "00:02.0"], [False])
threed = [g for g in gpus if g["slot"] == "02:00.0"]
check("la ligne « 3D controller » (classe 0302) est reconnue comme un GPU",
      len(threed), 1)
check("la carte 3D est classee nvidia et discrete",
      [(g["vendor"], g["discrete"]) for g in threed], [("nvidia", True)])

# cpu_topology() actually runs against this machine's real sysfs - there is
# no captured-text form to feed it (unlike parse_gpus), so only its shape and
# internal consistency can be checked without hardcoding a value specific to
# whatever CPU happens to run the test suite.
topo = hardware.cpu_topology()
check("cpu_topology rend les cles attendues",
      {"model", "total_cpus", "hybrid", "performance_cpus"} <= set(topo.keys()), True)

total = topo["total_cpus"]
performance = topo["performance_cpus"]
check("performance_cpus ne contient pas de doublon",
      len(performance), len(set(performance)))
check("performance_cpus tient dans le nombre total de cpus en ligne",
      all(0 <= c < total for c in performance), True)
efficiency = set(range(total)) - set(performance)
check("performance et le reste des coeurs ne se recoupent pas",
      set(performance) & efficiency, set())
check("leur reunion couvre tous les cpus en ligne",
      set(performance) | efficiency, set(range(total)))
check("le drapeau hybride s accorde avec l existence de deux classes de coeurs",
      topo["hybrid"], 0 < len(performance) < total)

# --- isolation_plan: la derivation que le moteur ne fait plus ------------- #
# Regression guard: les deux chemins heureux du brief doivent rester verts.
check("hybrid: les P-cores sont isoles",
      hardware.isolation_plan({"hybrid": True, "performance_cpus": [0, 1, 2, 3],
                               "total_cpus": 8}),
      {"isolcpus": "0-3", "nohz_full": "0-3"})
check("uniforme: tout sauf cpu0",
      hardware.isolation_plan({"hybrid": False, "performance_cpus": [],
                               "total_cpus": 4}),
      {"isolcpus": "1-3", "nohz_full": "1-3"})
check("snapshot vide ne leve pas",
      hardware.isolation_plan({}), {"isolcpus": "", "nohz_full": ""})
check("un seul cpu: rien a isoler",
      hardware.isolation_plan({"hybrid": False, "performance_cpus": [],
                               "total_cpus": 1}),
      {"isolcpus": "", "nohz_full": ""})
check("cpu_ranges compresse", hardware.cpu_ranges([0, 1, 2, 3, 8]), "0-3,8")
check("cpu_ranges vide", hardware.cpu_ranges([]), "")

# ABSENT (rien a isoler) et MALFORME (snapshot qui ment) sont distingues.
# isolation_plan() finit sur la ligne de commande noyau (nohz_full=...) et
# la liste blanche GRUB en aval ne garde que l injection shell, pas la
# validite semantique - donc filtrer les entrees fautives laisserait passer
# une plage plausible tiree d un snapshot dont on vient de prouver qu il
# est faux. Refuser est le seul comportement sur qui compter.
check_raises(
    "performance_cpus avec une chaine",
    hardware.HardwareError,
    lambda: hardware.isolation_plan(
        {"hybrid": True, "performance_cpus": [0, "x"], "total_cpus": 8}
    ),
)
check_raises(
    "performance_cpus avec True (piege bool-est-un-int)",
    hardware.HardwareError,
    lambda: hardware.isolation_plan(
        {"hybrid": True, "performance_cpus": [0, True], "total_cpus": 8}
    ),
)
check_raises(
    "performance_cpus avec un numero de cpu negatif",
    hardware.HardwareError,
    lambda: hardware.isolation_plan(
        {"hybrid": True, "performance_cpus": [-1, 0, 1], "total_cpus": 8}
    ),
)
check_raises(
    "performance_cpus avec un numero de cpu >= total_cpus",
    hardware.HardwareError,
    lambda: hardware.isolation_plan(
        {"hybrid": True, "performance_cpus": [0, 1, 8], "total_cpus": 8}
    ),
)

# --------------------------------------------------------------------------- #
# host_smbios: lecture DMI                                                    #
# --------------------------------------------------------------------------- #
# On sert un faux /sys/class/dmi/id plutot que celui de la machine : le test
# doit valider la mise en forme, pas la carte mere du builder.
with tempfile.TemporaryDirectory() as _dmi:
    _d = pathlib.Path(_dmi)
    (_d / "bios_vendor").write_text("American Megatrends Inc.\n")
    (_d / "bios_version").write_text("2404\n")
    (_d / "sys_vendor").write_text("ASUS\n")
    (_d / "board_name").write_text("ROG STRIX B660-G GAMING WIFI\n")
    # Present mais vide : doit disparaitre, pas rendre une entree vide.
    (_d / "board_version").write_text("\n")
    # chassis_* absent en entier : la table entiere doit sauter.
    smb = hardware.host_smbios(root=str(_d))

    check("table bios", smb["bios"],
          {"vendor": "American Megatrends Inc.", "version": "2404"})
    check("table system", smb["system"], {"manufacturer": "ASUS"})
    check("table baseBoard", smb["baseBoard"],
          {"product": "ROG STRIX B660-G GAMING WIFI"})
    check("un champ vide ne rend pas d'entree",
          "version" in smb.get("baseBoard", {}), False)
    check("une table sans aucun champ lisible saute",
          "chassis" in smb, False)

# Un repertoire DMI inexistant rend {} : le template n'emet alors aucun
# <sysinfo>, et le guest garde le SMBIOS de QEMU au lieu d'en annoncer un
# tronque.
check("pas de DMI du tout rend un dict vide",
      hardware.host_smbios(root="/nonexistent/dmi"), {})

# La lecture ne doit pas laisser DMI_ROOT deplace derriere elle. Lu sur
# hw_smbios, le module qui le definit et que host_smbios() deplace :
# hardware.DMI_ROOT n'en est qu'une copie, qui ne bougerait jamais.
import hw_smbios  # noqa: E402
_avant = hw_smbios.DMI_ROOT
hardware.host_smbios(root="/nonexistent/dmi")
check("DMI_ROOT restaure apres lecture", hw_smbios.DMI_ROOT, _avant)


if failures:
    print(f"FAIL ({len(failures)})")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK - hardware detection checks passed")
