#!/bin/bash
# Tests for scripts/hw-blackbox.py against a fake hwmon tree.
#
# The recorder exists to capture a failure that cannot be reproduced on demand
# (an instant platform halt), so its drift alerting and its rotation have to be
# proven here rather than in production.
# Run: scripts/tests/test_hw_blackbox.sh

set -uo pipefail

BB="$(cd "$(dirname "$0")/.." && pwd)/hw-blackbox.py"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

CHIP="$TMP/sys/hwmon2"
mkdir -p "$CHIP" "$TMP/sys/hwmon0" "$TMP/sys/hwmon1"
echo acpitz   > "$TMP/sys/hwmon0/name"
echo coretemp > "$TMP/sys/hwmon1/name"
echo nct6798  > "$CHIP/name"

set_rail() { echo "$2" > "$CHIP/in${1}_input"; }
for i in 0 1 4; do set_rail "$i" 1000; done
echo 49000 > "$CHIP/temp1_input"
echo 69000 > "$CHIP/temp8_input"
echo 61500 > "$CHIP/temp2_input"   # CPUTIN
echo 55000 > "$CHIP/temp3_input"   # AUXTIN0
echo 75000 > "$CHIP/temp11_input"
echo 1185  > "$CHIP/fan1_input"
echo 1638  > "$CHIP/fan2_input"
echo 1000000 > "$TMP/energy_uj"

# The NVMe chip sorts *after* nct6798 here, so resolving it proves the lookup is
# by name and not by whichever index happens to come first.
mkdir -p "$TMP/sys/hwmon3"
echo nvme  > "$TMP/sys/hwmon3/name"
echo 59000 > "$TMP/sys/hwmon3/temp1_input"

# One spd5118 hwmon per DDR5 module, named after its SPD hub's I2C address. The
# indexes are deliberately out of address order: the column must follow the
# module, not whichever hwmon number the kernel handed out this boot.
for dimm in 6:10-0053:66000 5:10-0051:68500; do
    IFS=: read -r idx addr temp <<<"$dimm"
    mkdir -p "$TMP/sys/hwmon$idx" "$TMP/i2c/$addr"
    echo spd5118 > "$TMP/sys/hwmon$idx/name"
    echo "$temp" > "$TMP/sys/hwmon$idx/temp1_input"
    ln -s "$TMP/i2c/$addr" "$TMP/sys/hwmon$idx/device"
done

# Slow sensors: two ath10k radios (named by PCI address), two drivetemp disks
# (named by block device, through the SCSI device), one NVIDIA GPU listed from
# the PCI bus and read through a fake nvidia-smi.
for w in 8/0000:0a:00.0/55000 7/0000:0b:00.0/48000; do
    IFS=/ read -r idx addr temp <<<"$w"
    mkdir -p "$TMP/sys/hwmon$idx" "$TMP/pcidev/$addr"
    echo ath10k_hwmon > "$TMP/sys/hwmon$idx/name"
    echo "$temp" > "$TMP/sys/hwmon$idx/temp1_input"
    ln -s "$TMP/pcidev/$addr" "$TMP/sys/hwmon$idx/device"
done
for d in 10/4:0:0:0/sda/26000 11/6:0:0:0/sdb/33000; do
    IFS=/ read -r idx scsi disk temp <<<"$d"
    mkdir -p "$TMP/sys/hwmon$idx" "$TMP/scsi/$scsi/block/$disk"
    echo drivetemp > "$TMP/sys/hwmon$idx/name"
    echo "$temp" > "$TMP/sys/hwmon$idx/temp1_input"
    ln -s "$TMP/scsi/$scsi" "$TMP/sys/hwmon$idx/device"
done
for dev in 0000:01:00.0/0x10de/0x030000 0000:00:17.0/0x8086/0x010601 0000:00:02.0/0x8086/0x030000; do
    IFS=/ read -r addr vendor class <<<"$dev"
    mkdir -p "$TMP/pci/devices/$addr"
    echo "$vendor" > "$TMP/pci/devices/$addr/vendor"
    echo "$class" > "$TMP/pci/devices/$addr/class"
done
# PCIe link health: like the real /sys/bus/pci/devices, the GPU entry is a
# link into the device tree, under its bridge port 00:01.0. Both carry AER
# totals; the port carries the link status. The integrated GPU (00:02.0) sits
# on the root complex and has no AER files, so it must get no column.
aer() {  # dir cor nonfatal fatal
    printf 'RxErr 0\nBadTLP %s\nTOTAL_ERR_COR %s\n' "$2" "$2" > "$1/aer_dev_correctable"
    printf 'CmpltTO 0\nTOTAL_ERR_NONFATAL %s\n' "$3" > "$1/aer_dev_nonfatal"
    printf 'DLP 0\nTOTAL_ERR_FATAL %s\n' "$4" > "$1/aer_dev_fatal"
}
PORT="$TMP/pcitree/pci0000:00/0000:00:01.0"
mkdir -p "$PORT/0000:01:00.0"
cp "$TMP/pci/devices/0000:01:00.0/"* "$PORT/0000:01:00.0/"
rm -r "$TMP/pci/devices/0000:01:00.0"
ln -s "$PORT/0000:01:00.0" "$TMP/pci/devices/0000:01:00.0"
aer "$PORT" 4 0 0
aer "$PORT/0000:01:00.0" 2 1 0
echo "16.0 GT/s PCIe" > "$PORT/current_link_speed"
echo 16 > "$PORT/current_link_width"
printf '#!/bin/sh\n[ -n "${FAKE_SMI_HANG:-}" ] && exec sleep "$FAKE_SMI_HANG"\necho "00000000:01:00.0, 41"\n' > "$TMP/nvidia-smi"
chmod +x "$TMP/nvidia-smi"
touch "$TMP/persistenced.socket"
export NIVUUS_NVIDIA_SMI="$TMP/nvidia-smi" NIVUUS_PERSISTENCED_SOCKET="$TMP/persistenced.socket"

# /proc/interrupts is per-CPU columns that must be summed, and carries plenty of
# lines that look similar (MCP vs MCE) — hence a realistic fake.
cat > "$TMP/interrupts" <<'EOF'
           CPU0       CPU1       CPU2
  9:        123        456        789   IO-APIC    9-fasteoi   acpi
 TRM:        967        967        974   Thermal event interrupts
 THR:          0          0          0   Threshold APIC interrupts
 MCE:          0          0          0   Machine check exceptions
 MCP:          5          6          6   Machine check polls
EOF

mkdir -p "$TMP/edac"   # present but with no controller, like this board

# Per-device interrupt counts. Both WiFi cards share one /proc/interrupts label
# ("ath10k_pci"), so the device has to be resolved through its PCI address and
# msi_irqs, never by name. The legacy-INTx device (ahci) has no msi_irqs and
# only an irq file. A non-device entry (new_id) must be skipped.
cat >> "$TMP/interrupts" <<'EOF'
 230:         10         20         30  IR-PCI-MSI-0000:0a:00.0    0-edge      ath10k_pci
 231:        100        200        300  IR-PCI-MSI-0000:0b:00.0    0-edge      ath10k_pci
 232:          7          0          0  IR-PCI-MSI-0000:01:00.0    0-edge      nvidia
  16:          1          1          1   IO-APIC   16-fasteoi   ahci[0000:00:17.0]
EOF
PCI="$TMP/pci"
for d in ath10k_pci/0000:0a:00.0:230 ath10k_pci/0000:0b:00.0:231 nvidia/0000:01:00.0:232; do
    path=${d%:*}; irq=${d##*:}
    mkdir -p "$PCI/drivers/$path/msi_irqs"; touch "$PCI/drivers/$path/msi_irqs/$irq"
done
mkdir -p "$PCI/drivers/ahci/0000:00:17.0"; echo 16 > "$PCI/drivers/ahci/0000:00:17.0/irq"
touch "$PCI/drivers/ahci/new_id"

# Block devices: in-flight requests, the state a hung disk or controller leaves.
for d in sdb:"       2        1" nvme0n1:"       0        0" dm-0:"       9        9"; do
    mkdir -p "$TMP/block/${d%%:*}"; echo "${d#*:}" > "$TMP/block/${d%%:*}/inflight"
done
mkdir -p "$TMP/pressure"
printf 'some avg10=6.03 avg60=5.92 avg300=2.72 total=1\nfull avg10=5.43 avg60=5.19 avg300=2.37 total=1\n' > "$TMP/pressure/io"
printf 'some avg10=0.00 avg60=0.00 avg300=0.00 total=1\nfull avg10=0.25 avg60=0.00 avg300=0.00 total=1\n' > "$TMP/pressure/memory"
printf 'MemTotal:       65000000 kB\nMemFree:         1000000 kB\nMemAvailable:   38067012 kB\n' > "$TMP/meminfo"
export NIVUUS_PCI="$PCI" NIVUUS_BLOCK="$TMP/block" NIVUUS_PSI="$TMP/pressure" NIVUUS_MEMINFO="$TMP/meminfo"

export NIVUUS_HWMON_NAME=nct6798
export NIVUUS_NVME_HWMON_NAME=nvme
export NIVUUS_INTERRUPTS="$TMP/interrupts"
export NIVUUS_EDAC="$TMP/edac"
export NIVUUS_RAPL="$TMP/energy_uj"
export NIVUUS_BLACKBOX="$TMP/bb.csv"
export NIVUUS_BLACKBOX_STATE="$TMP/state/baseline.json"
export NIVUUS_BLACKBOX_INTERVAL=0.02
export NIVUUS_BLACKBOX_BASELINE=5
export NIVUUS_BLACKBOX_UPS=0   # never query the upsd of the machine running the suite

PASS=0 FAIL=0
ok()  { PASS=$((PASS+1)); echo "  ok   — $1"; }
bad() { FAIL=$((FAIL+1)); echo "  FAIL — $1"; echo "         got: $2"; }
check()        { case "$3" in *"$2"*) ok "$1";; *) bad "$1" "$3";; esac; }
is_blank() { [ -z "$2" ] && ok "$1" || bad "$1" "'$2'"; }
check_absent() { case "$3" in *"$2"*) bad "$1" "$3";; *) ok "$1";; esac; }

# The module reads HWMON at import time from a module-level constant, so the
# fake root is injected by patching the constant before exec (see runner above).
export BB_PATH="$BB" FAKE_HWMON="$TMP/sys" FAKE_CHIP="$CHIP"
sample() { python3 -c '
import os, sys, importlib.util
spec = importlib.util.spec_from_file_location("bb", os.environ["BB_PATH"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.HWMON = os.environ["FAKE_HWMON"]
sys.argv = ["bb"] + sys.argv[1:]
sys.exit(mod.main())
' "$@" 2>&1; }

echo "== chip discovery by name, not index =="
out=$(sample once)
check "finds nct6798 among three chips" "peci" "$out"
check "records every rail present"      "in0,in1,in4" "$out"
check "reports PECI in degrees"         "69.0" "$out"
check "reports fan RPM"                 "1185,1638" "$out"

echo "== the CPU/disk/memory columns are present =="
check "NVMe temperature resolved by name" "59.0" "$out"
check "machine-check + thermal counters"  "mce,mcp,thr,trm" "$out"
check "sums MCP across CPUs (5+6+6)"      ",17," "$out"
check "sums TRM across CPUs (967x2+974)"  "2908" "$out"
check "memory-error columns exist"        "edac_ce,edac_ue" "$out"
check "memory errors read as blank here"  ",," "$(sed -n 2p <<<"$out")"

echo "== device activity: interrupts, in-flight I/O, pressure, memory =="
hdr=$(sed -n 1p <<<"$out"); row=$(sed -n 2p <<<"$out")
col() { python3 -c '
import sys; h=sys.argv[1].split(","); r=sys.argv[2].split(",")
print(r[h.index(sys.argv[3])] if sys.argv[3] in h else "MISSING")' "$hdr" "$row" "$1"; }
check "the two WiFi cards are told apart"  "60"   "$(col irq_ath10k_pci_0a:00.0)"
check "second card counted on its own IRQ" "600"  "$(col irq_ath10k_pci_0b:00.0)"
check "GPU interrupts recorded"            "7"    "$(col irq_nvidia_01:00.0)"
check "legacy INTx device read from irq"   "3"    "$(col irq_ahci_00:17.0)"
check_absent "driver control files skipped" "new_id" "$hdr"
check "in-flight requests summed (2+1)"    "3"    "$(col inflight_sdb)"
check_absent "device-mapper volumes skipped" "inflight_dm-0" "$hdr"
check "io full pressure (avg10)"           "5.43" "$(col psi_io_full)"
check "memory full pressure (avg10)"       "0.25" "$(col psi_mem_full)"
check "available memory in MiB"            "37175" "$(col mem_avail_mb)"

echo "== DDR5 module temperatures, one column per module =="
check "module at 10-0051 in degrees"       "68.5" "$(col dimm_10-0051_c)"
check "module at 10-0053 in degrees"       "66.0" "$(col dimm_10-0053_c)"
check "modules ordered by I2C address"     "dimm_10-0051_c,dimm_10-0053_c" "$hdr"

echo "== board probes and slow device sensors =="
check "CPUTIN recorded"                    "61.5" "$(col cputin)"
check "AUXTIN0 recorded"                   "55.0" "$(col auxtin0)"
check "WiFi radio named by PCI address"    "55.0" "$(col wifi_0a:00.0_c)"
check "second radio on its own column"     "48.0" "$(col wifi_0b:00.0_c)"
check "SATA disk named by block device"    "26.0" "$(col drive_sda_c)"
check "second disk on its own column"      "33.0" "$(col drive_sdb_c)"
check "GPU temperature via nvidia-smi"     "41.0" "$(col gpu_01:00.0_c)"
check_absent "non-NVIDIA PCI device skipped" "gpu_00:17.0" "$hdr"

echo "== PCIe link health of the graphics card =="
check "port corrected AER total"          "4"    "$(col aer_cor_00:01.0)"
check "GPU corrected AER total"           "2"    "$(col aer_cor_01:00.0)"
check "GPU non-fatal AER total"           "1"    "$(col aer_nonfatal_01:00.0)"
check "GPU fatal AER total"               "0"    "$(col aer_fatal_01:00.0)"
check "port link speed in GT/s"           "16.0" "$(col link_gts_00:01.0)"
check "port link width"                   "16"   "$(col link_width_00:01.0)"
check_absent "no link columns on the GPU itself" "link_gts_01:00.0" "$hdr"
check_absent "device without AER gets no column" "aer_cor_00:02.0" "$hdr"
check_absent "non-display device not watched"    "aer_cor_00:17.0" "$hdr"
warned=$(python3 -c '
import os, sys
sys.path.insert(0, os.path.dirname(os.environ["BB_PATH"]))
import hw_blackbox_pcie as p
msgs = []
s = p.PcieSensors(sys.argv[1], msgs.append)
s.values()
open(sys.argv[2] + "/aer_dev_correctable", "w").write("TOTAL_ERR_COR 9\n")
s.values(); s.values()
print("|".join(msgs))' "$PCI" "$PORT")
check "a rising AER total is journaled"   "AER cor errors on 0000:00:01.0" "$warned"
check "with before and after values"      "4 -> 9" "$warned"
case "$warned" in *"|"*) bad "logged once, not at every sample" "$warned";; *) ok "logged once, not at every sample";; esac
aer "$PORT" 4 0 0

echo "== nvidia-smi only runs while persistenced holds the card =="
mv "$TMP/persistenced.socket" "$TMP/persistenced.away"
out=$(sample once); hdr=$(sed -n 1p <<<"$out"); row=$(sed -n 2p <<<"$out")
check "GPU column kept while the VM owns the card" "gpu_01:00.0_c" "$hdr"
is_blank "GPU value blank while the VM owns the card" "$(col gpu_01:00.0_c)"
mv "$TMP/persistenced.away" "$TMP/persistenced.socket"

echo "== a hung slow sensor never stalls the per-second record =="
rm -f "$TMP/bb.csv"*
# The window (3 s) stays well inside the hang (10 s): a loop that waited on
# nvidia-smi would write at most one row in it, a healthy one ~150 at 20 ms.
# A 1 s window against a 3 s hang left too little room for interpreter
# start-up on a loaded CI runner (failed 2026-11-30 on an unrelated PR).
FAKE_SMI_HANG=10 timeout 12 python3 -c '
import os, sys, importlib.util, threading
spec = importlib.util.spec_from_file_location("bb", os.environ["BB_PATH"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.HWMON = os.environ["FAKE_HWMON"]
threading.Timer(3.0, lambda: os._exit(0)).start()
sys.argv = ["bb", "run"]
mod.main()
' >/dev/null 2>&1
rows=$(($(wc -l < "$TMP/bb.csv") - 1))
[ "$rows" -ge 20 ] && ok "kept sampling while nvidia-smi hung ($rows rows)" \
                   || bad "kept sampling while nvidia-smi hung" "$rows rows"
hdr=$(head -1 "$TMP/bb.csv"); row=$(tail -1 "$TMP/bb.csv")
is_blank "hung GPU reads blank" "$(col gpu_01:00.0_c)"
check "other slow sensors still read" "33.0" "$(col drive_sdb_c)"
rm -f "$TMP/bb.csv"*

echo "== a changed column set starts a new file instead of mixing layouts =="
rm -f "$TMP/bb.csv"*
echo "ts,in0,old_layout" > "$TMP/bb.csv"; echo "1.0,1,2" >> "$TMP/bb.csv"
timeout 5 python3 -c '
import os, sys, importlib.util, threading
spec = importlib.util.spec_from_file_location("bb", os.environ["BB_PATH"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.HWMON = os.environ["FAKE_HWMON"]
threading.Timer(0.5, lambda: os._exit(0)).start()
sys.argv = ["bb", "run"]
mod.main()
' >/dev/null 2>&1
check "the old layout is kept aside"  "old_layout" "$(head -1 "$TMP/bb.csv.1" 2>/dev/null)"
check_absent "the new file has only the new header" "old_layout" "$(cat "$TMP/bb.csv")"
rm -f "$TMP/bb.csv"*

echo "== a rising machine-check count is reported =="
sed -i 's/^ MCE:          0          0          0/ MCE:          0          0          1/' "$TMP/interrupts"
out2=$(timeout 5 python3 -c '
import os, sys, importlib.util, threading
spec = importlib.util.spec_from_file_location("bb", os.environ["BB_PATH"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.HWMON = os.environ["FAKE_HWMON"]
threading.Timer(0.4, lambda: os.system("sed -i \"s/^ MCE:          0          0          1/ MCE:          0          0          9/\" " + os.environ["NIVUUS_INTERRUPTS"])).start()
threading.Timer(1.0, lambda: os._exit(0)).start()
sys.argv = ["bb", "run"]
mod.main()
' 2>&1 >/dev/null)
check "flags the machine-check rise" "MCE counter rose 1 -> 9" "$out2"
sed -i 's/^ MCE:          0          0          9/ MCE:          0          0          0/' "$TMP/interrupts"
rm -f "$TMP/bb.csv"*

echo "== fail-open: unknown chip must not crash =="
out=$(NIVUUS_HWMON_NAME=nosuchchip sample once)
rc=$?
check "explains that nothing is recorded" "not found" "$out"
[ "$rc" = 0 ] && ok "exits 0 without a chip" || bad "exits 0 without a chip" "rc=$rc"

echo "== fail-open: a vanished sensor leaves an empty field =="
mv "$CHIP/fan2_input" "$TMP/fan2.away"
out=$(sample once)
check "still emits a row" "in0" "$out"
mv "$TMP/fan2.away" "$CHIP/fan2_input"

echo "== drift alerting is baseline-relative, not mapping-dependent =="
rm -rf "$TMP/state" "$TMP/bb.csv"
timeout 5 python3 -c '
import os, sys, importlib.util, threading
spec = importlib.util.spec_from_file_location("bb", os.environ["BB_PATH"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.HWMON = os.environ["FAKE_HWMON"]
threading.Timer(1.5, lambda: os._exit(0)).start()
sys.argv = ["bb", "run"]
mod.main()
' >/dev/null 2>"$TMP/err1"
[ -s "$NIVUUS_BLACKBOX_STATE" ] && ok "learns and persists a baseline" \
                               || bad "learns and persists a baseline" "pas de fichier"
check_absent "stays quiet while rails are steady" "drifted" "$(cat "$TMP/err1")"

echo "== the baseline records a band, not just a median =="
python3 -c '
import json, sys
ref = json.load(open(sys.argv[1]))
assert all(isinstance(v, dict) and {"med","lo","hi"} <= set(v) for v in ref.values()), ref
print("ok")' "$NIVUUS_BLACKBOX_STATE" >/dev/null 2>&1 \
  && ok "each rail stores med + lo + hi" \
  || bad "each rail stores med + lo + hi" "$(cat "$NIVUUS_BLACKBOX_STATE")"

echo "== a rail swinging inside its own band is not drift =="
# Relearn with a rail that legitimately swings, the way Vcore does under load.
#
# LE BALANCEMENT AVANCE D UN CRAN PAR LECTURE DU PRODUIT, JAMAIS SUR L HORLOGE.
# Il tournait dans un fil demon toutes les 10 ms pendant que l echantillonneur
# lisait toutes les 20 ms (NIVUUS_BLACKBOX_INTERVAL) : deux horloges, un cycle
# de SIX valeurs, donc un BATTEMENT. Une phase malheureuse faisait sauter
# l indice 3 - le pic a 870 - pendant les 40 echantillons d apprentissage, la
# bande s arretait a 780, et le premier 870 vu ensuite se lisait comme une
# derive de 11,5 %. Le test echouait alors une fois sur huit (mesure du
# 2026-09-05, 8 tours), en accusant un produit qui avait parfaitement raison :
# face a une bande 620-780, un 870 EST hors bande.
#
# Cadencer le stimulus sur les lectures rend la couverture DETERMINISTE - 40
# echantillons sur un cycle de 6 voient chaque phase au moins six fois - et
# rend le test PLUS fort : il verifie desormais vraiment ce qu il affirme,
# c est-a-dire qu une bande apprise sur tout le balancement ne crie pas dessus.
# Le produit n est pas touche : le vrai read_int est appele, le vrai fichier
# est ouvert et relu. Seule la DATE du stimulus change.
rm -rf "$TMP/state" "$TMP/bb.csv"
NIVUUS_BLACKBOX_BASELINE=40 timeout 6 python3 -c '
import os, sys, importlib.util, threading, itertools
spec = importlib.util.spec_from_file_location("bb", os.environ["BB_PATH"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.HWMON = os.environ["FAKE_HWMON"]
chip = os.environ["FAKE_CHIP"]
swing = itertools.cycle([620, 700, 780, 870, 780, 700])
_real = mod.read_int
def read_int(path):
    if path.endswith("in0_input"):
        open(chip + "/in0_input", "w").write(str(next(swing)) + "\n")
    return _real(path)
mod.read_int = read_int
threading.Timer(2.5, lambda: os._exit(0)).start()
sys.argv = ["bb", "run"]
mod.main()
' >/dev/null 2>"$TMP/err_band"
# LA PRECONDITION AVANT L ABSENCE, et c est le second defaut de ce bloc. Une
# assertion d absence est verte quand le produit se comporte bien ET quand il
# n a jamais tourne : mesure du 2026-09-05, un BB_PATH casse faisait planter le
# python et "raises no alert" passait au vert sur une trace de pile. On exige
# donc d abord que la fenetre d apprentissage ait VU tout le balancement -
# faute de quoi l absence d alerte ne prouverait rien.
python3 -c '
import json, sys
r = json.load(open(sys.argv[1]))["in0"]
sys.exit(0 if r["lo"] <= 620 and r["hi"] >= 870 else 1)' "$NIVUUS_BLACKBOX_STATE" 2>/dev/null \
  && ok "the learning window observed the whole swing" \
  || bad "the learning window observed the whole swing" "$(cat "$NIVUUS_BLACKBOX_STATE" 2>/dev/null)"
check_absent "a wide-swinging rail raises no alert" "rail in0 drifted" "$(cat "$TMP/err_band")"
python3 -c '
import json, sys
r = json.load(open(sys.argv[1]))["in0"]; band = r["hi"] - r["lo"]
sys.exit(0 if band > 100 else 1)' "$NIVUUS_BLACKBOX_STATE" \
  && ok "learns a wide band for a swinging rail" \
  || bad "learns a wide band for a swinging rail" "$(cat "$NIVUUS_BLACKBOX_STATE")"

echo "== a sagging rail is reported =="
rm -rf "$TMP/state" "$TMP/bb.csv"
set_rail 0 1000
timeout 5 python3 -c '
import os, sys, importlib.util, threading
spec = importlib.util.spec_from_file_location("bb", os.environ["BB_PATH"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.HWMON = os.environ["FAKE_HWMON"]
threading.Timer(1.5, lambda: os._exit(0)).start()
sys.argv = ["bb", "run"]
mod.main()
' >/dev/null 2>&1
set_rail 1 900   # -10 % from the learned 1000
timeout 5 python3 -c '
import os, sys, importlib.util, threading
spec = importlib.util.spec_from_file_location("bb", os.environ["BB_PATH"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.HWMON = os.environ["FAKE_HWMON"]
threading.Timer(1.0, lambda: os._exit(0)).start()
sys.argv = ["bb", "run"]
mod.main()
' >/dev/null 2>"$TMP/err2"
check "names the drifting rail"   "rail in1 drifted" "$(cat "$TMP/err2")"
check "quantifies the deviation"  "10.0%" "$(cat "$TMP/err2")"
n=$(grep -c "rail in1 drifted" "$TMP/err2")
[ "$n" = 1 ] && ok "alerts once, not every sample" \
             || bad "alerts once, not every sample" "$n alertes"

echo "== the log is a parseable CSV with a header =="
head -1 "$NIVUUS_BLACKBOX" | grep -q "^ts,in0" && ok "header written once" \
                                               || bad "header written once" "$(head -1 "$NIVUUS_BLACKBOX")"
cols=$(head -1 "$NIVUUS_BLACKBOX" | tr ',' '\n' | wc -l)
row=$(sed -n 2p "$NIVUUS_BLACKBOX" | tr ',' '\n' | wc -l)
[ "$cols" = "$row" ] && ok "rows match the header width" \
                     || bad "rows match the header width" "$cols vs $row"

echo "== rotation keeps the log bounded =="
rm -f "$TMP/bb.csv"*
NIVUUS_BLACKBOX_MAX=400 timeout 5 python3 -c '
import os, sys, importlib.util, threading
spec = importlib.util.spec_from_file_location("bb", os.environ["BB_PATH"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.HWMON = os.environ["FAKE_HWMON"]
threading.Timer(1.5, lambda: os._exit(0)).start()
sys.argv = ["bb", "run"]
mod.main()
' >/dev/null 2>&1
[ -f "$TMP/bb.csv.1" ] && ok "rotates past the size ceiling" \
                       || bad "rotates past the size ceiling" "pas de bb.csv.1"
big=$(find "$TMP" -name 'bb.csv*' -size +2k | wc -l)
[ "$big" = 0 ] && ok "no file grows unbounded" || bad "no file grows unbounded" "$big fichiers"

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
