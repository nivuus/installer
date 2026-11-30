#!/usr/bin/env python3
"""Tests for the generated production domain (sub-project C): the vCPU plan
and the XML domain_xml() renders from it - firmware, passthrough, SMBIOS,
shares, hypervisor masking, the two install media, and what the libvirt CPU
hook reads back. domain.py's command line (argv wiring, the define guards,
main() on this machine) is in test_windows_guest_production_domain_main.py.

Run: python3 console/tests/test_windows_guest_production_domain.py
"""
import pathlib
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from production_domain_fixture import (  # noqa: E402
    GPU, NVME, check, check_raises, failures)

import domain  # noqa: E402
import qemu_build  # noqa: E402


def parse_cpuset(cpuset_str: str) -> set:
    """Parse a cpuset string like '14-15' or '0,2,4-6' into a set of CPU indices."""
    result = set()
    for part in cpuset_str.split(","):
        if "-" in part:
            start, end = part.split("-")
            result.update(range(int(start), int(end) + 1))
        else:
            result.add(int(part))
    return result


# The i9-12900K's 8 P-cores expose 16 threads, 0..15.
plan = domain.vcpu_plan(list(range(16)))
check("vcpu count", plan["vcpus"], 14)
check("cores", plan["cores"], 7)
check("threads", plan["threads"], 2)
check("emulator cpuset", plan["emulator_cpuset"], "14-15")
check("first pin", plan["vcpupin"][0], (0, 0))
check("last pin", plan["vcpupin"][-1], (13, 13))
check("pin count matches vcpus", len(plan["vcpupin"]), 14)
# Invariant: union of all pinned CPUs and emulator CPUs equals the input pool.
# Parse emulator_cpuset from the returned string to verify it's correct.
pinned_cpus = set(cpu for _, cpu in plan["vcpupin"])
emulator_cpus = parse_cpuset(plan["emulator_cpuset"])
check("16-CPU invariant: all CPUs accounted for",
      pinned_cpus | emulator_cpus, set(range(16)))

# An odd remainder must drop a thread rather than break SMT pairing, and the
# CPU it frees goes to the emulator rather than being left idle.
odd = domain.vcpu_plan(list(range(11)))
check("odd pool keeps pairs", odd["vcpus"], 8)
check("odd pool cores", odd["cores"], 4)
check("odd pool emulator takes every leftover", odd["emulator_cpuset"], "8-10")
# Invariant: union of all pinned CPUs and emulator CPUs equals the input pool.
# Parse emulator_cpuset from the returned string to verify it's correct.
pinned_odd = set(cpu for _, cpu in odd["vcpupin"])
emulator_odd = parse_cpuset(odd["emulator_cpuset"])
check("11-CPU invariant: all CPUs accounted for",
      pinned_odd | emulator_odd, set(range(11)))

check_raises("pool too small", domain.DomainError, lambda: domain.vcpu_plan([0, 1, 2]))

# Non-contiguous pool must raise DomainError to prevent silent CPU loss
check_raises("non-contiguous pool is refused", domain.DomainError,
             lambda: domain.vcpu_plan([0, 1, 2, 3, 4, 5, 10, 15]))

# All-duplicate pool must raise DomainError to prevent degenerate zero-vcpu plans
check_raises("all-duplicate pool is refused", domain.DomainError,
             lambda: domain.vcpu_plan([5, 5, 5, 5]))

xml_text = domain.domain_xml(gpu_functions=GPU, nvme=NVME, plan=plan)
root = ET.fromstring(xml_text)

check("domain name", root.findtext("name"), "Windows")
check("kvm domain", root.get("type"), "kvm")
check("vcpu count", root.findtext("vcpu"), "14")

topo = root.find("cpu/topology")
check("cores", topo.get("cores"), "7")
check("threads", topo.get("threads"), "2")

check("emulatorpin", root.find("cputune/emulatorpin").get("cpuset"), "14-15")
check("vcpupin entries", len(root.findall("cputune/vcpupin")), 14)

loader = root.find("os/loader")
check("secure boot loader", loader.text,
      "/usr/share/OVMF/OVMF_CODE_4M.secboot.fd")
check("loader is secure", loader.get("secure"), "yes")
check("nvram template", root.find("os/nvram").get("template"),
      "/usr/share/OVMF/OVMF_VARS_4M.ms.fd")
check("firmware autoselect absent", root.find("os").get("firmware"), None)
check("smm on", root.find("features/smm").get("state"), "on")

check("tpm model", root.find("devices/tpm").get("model"), "tpm-crb")
check("tpm version", root.find("devices/tpm/backend").get("version"), "2.0")

check("mac address", root.find("devices/interface/mac").get("address"),
      "52:54:00:48:e0:3e")
check("nic model", root.find("devices/interface/model").get("type"), "virtio")

hostdevs = root.findall("devices/hostdev")
check("three hostdevs", len(hostdevs), 3)
for hd in hostdevs:
    check("hostdev managed", hd.get("managed"), "yes")
    check("hostdev vfio driver", hd.find("driver").get("name"), "vfio")

check("s4 enabled", root.find("pm/suspend-to-disk").get("enabled"), "yes")
check("s3 disabled", root.find("pm/suspend-to-mem").get("enabled"), "no")

check("hugepages", root.find("memoryBacking/hugepages") is not None, True)
check("locked", root.find("memoryBacking/locked") is not None, True)
check("shared access", root.find("memoryBacking/access").get("mode"), "shared")

check("emulated video present", root.find("devices/video/model").get("type"), "vga")

# --------------------------------------------------------------------------- #
# SMBIOS: le guest doit decrire la machine hote, pas l'emulateur              #
# --------------------------------------------------------------------------- #
# Sans <sysinfo>, l'invite annonce Manufacturer=QEMU, Model="Standard PC (Q35
# + ICH9, 2009)" et un BIOS "Debian distribution of EDK II" / "BOCHS".
check("pas de sysinfo quand smbios est vide", root.find("sysinfo"), None)
check("pas de mode smbios quand smbios est vide", root.find("os/smbios"), None)

SMBIOS = {
    "bios": {"vendor": "American Megatrends Inc.", "version": "2404",
             "date": "04/04/2023"},
    "system": {"manufacturer": "ASUS", "product": "System Product Name"},
    "baseBoard": {"manufacturer": "ASUSTeK COMPUTER INC.",
                  "product": "ROG STRIX B660-G GAMING WIFI"},
    "chassis": {"manufacturer": "Default string"},
}
smb_root = ET.fromstring(
    domain.domain_xml(gpu_functions=GPU, nvme=NVME, plan=plan, smbios=SMBIOS)
)
check("sysinfo de type smbios", smb_root.find("sysinfo").get("type"), "smbios")
check("os/smbios en mode sysinfo", smb_root.find("os/smbios").get("mode"),
      "sysinfo")
check("vendeur BIOS de l'hote",
      smb_root.findtext("sysinfo/bios/entry[@name='vendor']"),
      "American Megatrends Inc.")
check("carte mere de l'hote",
      smb_root.findtext("sysinfo/baseBoard/entry[@name='product']"),
      "ROG STRIX B660-G GAMING WIFI")
check("constructeur systeme de l'hote",
      smb_root.findtext("sysinfo/system/entry[@name='manufacturer']"), "ASUS")

# libvirt REFUSE une entree <system> uuid differente de l'uuid du domaine, et
# l'omettre y retombe deja. En emettre une ne peut que casser le define.
check("aucune entree uuid dans system",
      smb_root.find("sysinfo/system/entry[@name='uuid']"), None)

# Un hote sans DMI lisible ne doit pas produire un <sysinfo> vide, qui ferait
# annoncer au guest un SMBIOS tronque au lieu de celui de QEMU.
empty_root = ET.fromstring(
    domain.domain_xml(gpu_functions=GPU, nvme=NVME, plan=plan, smbios={})
)
check("smbios vide ne rend aucun sysinfo", empty_root.find("sysinfo"), None)
check("vnc listens locally", root.find("devices/graphics").get("listen"), "127.0.0.1")

# Le partage unique « Data » exposait /media/data EN ENTIER : quatre partages
# cibles l ont remplace le 2026-08-26.
check("les tags de partage",
      [t.get("dir") for t in root.findall("devices/filesystem/target")],
      ["Downloads", "Games", "Console", "ConsoleSave"])

# Hypervisor masking, reinstated 2026-09-15 (the 2026-08-22 spec had refused
# it at framing). The three pieces are checked individually so a failure
# names the offender, and the emulator is the anti-detection build: the
# masking is useless on Debian's QEMU, which still says "QEMU" everywhere.
check("kvm hidden", root.find("features/kvm/hidden").get("state"), "on")
check("vendor_id sur la feuille Hyper-V",
      root.find("features/hyperv/vendor_id").get("state"), "on")
check("bit hypervisor retire du CPUID",
      root.find("cpu/feature[@name='hypervisor']").get("policy"), "disable")
check("l emulateur est le QEMU anti-detection",
      root.find("devices/emulator").text, qemu_build.EMULATOR)
check("un emulateur explicite est honore",
      ET.fromstring(domain.domain_xml(gpu_functions=GPU, nvme=NVME, plan=plan,
                                      emulator="/usr/bin/qemu-system-x86_64")
                    ).find("devices/emulator").text,
      "/usr/bin/qemu-system-x86_64")
check("no sysinfo", root.find("sysinfo") is None, True)
check("no smbios mode", root.find("os/smbios") is None, True)
check("no vBIOS override", root.find("devices/hostdev/rom") is None, True)
check("no i6300esb watchdog",
      [w.get("model") for w in root.findall("devices/watchdog")], ["itco"])

# --- les deux medias d installation -------------------------------------- #
# Le gabarit de production ne montait AUCUN cdrom et son unique <boot order>
# portait sur le NVMe : `define` puis `start` auraient donc demarre un disque
# vierge et Windows Setup ne se serait jamais lance. Et il en faut DEUX, pas
# un : l ISO que build.py produit n est PAS amorcable, c est le media de
# reponses et de charge utile que Setup lit une fois demarre depuis le media
# officiel. C est pour cela que seul le media officiel porte un ordre.
xml_install = domain.domain_xml(gpu_functions=GPU, nvme=NVME, plan=plan,
                                windows_iso="/media/backup/ltsc.iso",
                                unattend_iso="/var/lib/nivuus/guest/nivuus-unattend.iso")
install_root = ET.fromstring(xml_install)

install_cdroms = [d for d in install_root.findall("devices/disk")
                  if d.get("device") == "cdrom"]
check("le domaine d installation monte deux medias", len(install_cdroms), 2)
check("les deux medias sont bien ceux demandes",
      sorted(c.find("source").get("file") for c in install_cdroms),
      ["/media/backup/ltsc.iso",
       "/var/lib/nivuus/guest/nivuus-unattend.iso"])
# Forme reprise telle quelle de domain-test.xml.j2, qui a servi a de vraies
# installations : bus sata, cibles sdb/sdc, readonly sur les deux.
check("les deux medias sont sur le bus sata",
      [c.find("target").get("bus") for c in install_cdroms], ["sata", "sata"])
# APPARIE, pas ensembliste : « sdb et sdc sont tous deux presents » reste vrai
# si les deux medias sont intervertis, et un media officiel monte sur sdc
# derriere une ISO de reponses sur sdb est un domaine qui n installe rien.
# Meme trou que --password-file / --apollo-password-file a la tache 3.
_par_lecteur = {c.find("target").get("dev"): c.find("source").get("file")
                for c in install_cdroms}
check("chaque media est sur SON lecteur", _par_lecteur,
      {"sdb": "/media/backup/ltsc.iso",
       "sdc": "/var/lib/nivuus/guest/nivuus-unattend.iso"})
check("les deux medias sont en lecture seule",
      [c.find("readonly") is not None for c in install_cdroms], [True, True])

# TWO boot orders in the install domain, and which carries which is the
# whole design (guest/boot_once.py): the NVMe FIRST, so Setup's own reboots
# land on the system it is installing; the Windows medium SECOND, so OVMF
# keeps the one-shot BootNext entry domain.py seeds for the first boot. The
# answer ISO never takes one: it is not bootable.
check("two boot orders in the install domain",
      xml_install.count("<boot order="), 2)
booting = [c for c in install_cdroms if c.find("boot") is not None]
check("the medium carries order 2, the answer ISO none",
      [(c.find("source").get("file"), c.find("boot").get("order"))
       for c in booting],
      [("/media/backup/ltsc.iso", "2")])
check("the install medium is read as the qcow2 overlay it is",
      [c.find("driver").get("type") for c in install_cdroms
       if c.find("source").get("file") == "/media/backup/ltsc.iso"], ["qcow2"])
check("the NVMe boots first during the install too",
      [h.find("boot").get("order") for h in install_root.findall("devices/hostdev")
       if h.find("boot") is not None], ["1"])
check("the varstore template is the Secure Boot one domain.py seeds from",
      install_root.find("os/nvram").get("template"), domain.NVRAM_TEMPLATE)

# Le domaine de regime : aucun media, et c est le NVMe qui amorce a nouveau.
check("le domaine de regime ne monte aucun cdrom", "cdrom" in xml_text, False)
check("le domaine de regime a un seul ordre de demarrage",
      xml_text.count("<boot order="), 1)
_nvme_boot = [h for h in root.findall("devices/hostdev")
              if h.find("source/address").get("bus") == "0x03"]
check("et c est le NVMe qui le porte",
      _nvme_boot[0].find("boot").get("order"), "1")

# Les deux medias vont ENSEMBLE : le media officiel seul bloque Setup sur sa
# premiere question (il n y a pas de clavier sur une console sans ecran), et
# l ISO de reponses seule n est pas amorcable du tout. Une paire incomplete
# est donc un refus, jamais un domaine a moitie configure.
check_raises("le media officiel seul est refuse", domain.DomainError,
             lambda: domain.domain_xml(gpu_functions=GPU, nvme=NVME, plan=plan,
                                       windows_iso="/m/w.iso"))
check_raises("l ISO de reponses seule est refusee", domain.DomainError,
             lambda: domain.domain_xml(gpu_functions=GPU, nvme=NVME, plan=plan,
                                       unattend_iso="/v/u.iso"))
try:
    domain.install_media("/m/w.iso", None)
except domain.DomainError as exc:
    check("le refus nomme le media manquant", "answer ISO" in str(exc), True)
check("aucun media donne veut dire regime, pas refus",
      domain.install_media(None, None), None)
# Une chaine vide est un « pas de media », pas un chemin : sans cela une
# reponse vide du magasinier produirait <source file=''/>, que libvirt accepte
# et que QEMU refuse ensuite au demarrage.
check("une chaine vide compte comme absente",
      domain.install_media("", "   "), None)
check("la paire complete est rendue telle quelle",
      domain.install_media("/m/w.iso", "/v/u.iso"),
      {"windows_iso": "/m/w.iso", "unattend_iso": "/v/u.iso"})

# vm-cpu-partition.sh derives the HOST cpuset from cputune, reading the domain
# XML libvirt feeds it on stdin. It parses cputune/{vcpupin,emulatorpin,
# iothreadpin}@cpuset with ElementTree. Replicate that parse here: if the
# generated XML ever stops matching it, the CPU partitioning breaks with no
# error message at all — the hook exits 0 by design and only
# /var/log/libvirt-cpu-hook.log would show it.
pinned = set()
for tune in root.findall("cputune"):
    for tag in ("vcpupin", "emulatorpin", "iothreadpin"):
        for el in tune.findall(tag):
            for part in el.get("cpuset", "").split(","):
                if "-" in part:
                    lo, hi = part.split("-")
                    pinned |= set(range(int(lo), int(hi) + 1))
                elif part:
                    pinned.add(int(part))

check("hook sees every pinned CPU", pinned, set(range(16)))

# Quatre partages CIBLES, jamais la racine : virtiofsd tourne en root et le mode
# passthrough ne porte aucun filet de permissions, donc ce qui est expose l est
# sans filtre. Exposer /media/data en entier mettait 17 To a portee d un incident
# dans un invite ouvert au streaming.
import re as _re  # noqa: E402 - deliberately here, under the measurement it belongs to
_srcs = _re.findall(r"<source dir='([^']+)'/>", xml_text)
check("quatre partages", len(_srcs), 4)
check("aucun partage n expose une racine",
      any(s in ("/media/data", "/media/backup") for s in _srcs), False)
check("tous les partages sont des sous-dossiers",
      all(s.count("/") >= 3 for s in _srcs), True)

if failures:
    print(f"FAIL ({len(failures)})")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK - production domain checks passed")
