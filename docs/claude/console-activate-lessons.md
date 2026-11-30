# Console activation: run-time defects and test-double lessons

* **Three run-time-only defects fixed 2026-08-28, task 4 of
  `2026-08-28-console-observabilite`** — none visible from reading either
  file alone, all found by tracing what the OTHER phase's own code does to
  this one's state:
  1. **The regime domain used to feed a silent, permanent replay loop.**
     Once `guest-ready-watch.py` redefines the domain without install media
     (see the `activate` bullet in [installer-console-package.md](installer-console-package.md)), `guest_domain_step.DomainProbe.domain_defined()` used
     to look only for the two install-media ISO paths — absent on a regime
     domain — so it read "not done" and replayed `domain.py define`
     *without* `--keyed-varstore` (that flag is `guest-ready-watch.py`'s own
     escape hatch, never this step's), which hit `guard_fresh_varstore()`
     forever (the varstore the earlier media-carrying `define` already
     created never goes away) and refused with a remedy —
     `virsh undefine Windows --nvram` — that would have **reinstalled
     Windows over a console that already works**. `domain_defined()` now
     also checks the passthrough disk's own PCI address, read from the
     `<hostdev>`'s `<source>` element (`hostdev_source_addresses()`,
     measured 2026-08-28 against `virsh dumpxml Windows` on the real
     production domain: the source address is exactly
     `domain='0x0000' bus='0x03' slot='0x00' function='0x0'`, matching
     `lspci`'s `144d:a808` at `0000:03:00.0`, and libvirt never touches its
     attribute order the way it does the SIBLING guest-side `<address
     type='pci' .../>` a few lines below, which is not this identity and is
     deliberately never read as it) — and treats a media-less domain
     already carrying the right disk as a **terminal, legitimate** outcome.
  2. **The same predicate never noticed a changed `dedicated_nvme`.**
     `source_iso`/`iso_out` are FIXED paths under the guest workdir,
     unrelated to which physical disk was chosen — build reruns, `define`
     silently didn't. The PCI-address check above fixes both defects at
     once: media match alone is no longer sufficient, the disk must also
     agree.
  3. **`guest-ready-watch.py` logged "installation non demarree" every 2
     minutes forever, on a console that was simply resting** (most of a
     console's life, between sessions) — the timer never distinguished "just
     went not-running" from "still not running, same as last tick". It now
     logs the transition once, via a `not_started_reported` flag in its own
     persisted state, and stays silent until a genuine transition (running,
     then not-running again) clears it.
  Tests: `test_console_guest_steps.py` (regime-domain and changed-disk
  cases, plus `hostdev_source_addresses()`/`domain_matches_disk()` directly)
  and `test_console_guest_ready.py` (silence across repeated ticks, a
  resumed message after a genuine transition) — both proven to fail against
  the pre-fix code (`git stash` the two implementation files, rerun) before
  being proven to pass against it, `__pycache__` purged, `python -B`.

`hardware.py` is now split by that same principle: `installer/common/hardware.py`
detects **capabilities** (coarse: is there an IOMMU, a discrete GPU, a spare
NVMe — `list_gpus` no longer carries `ids`, `cpu_topology` no longer carries
`isolcpus`), and `console/hardware.py` detects the **details** in its resolve
phase.

`console/hardware.py` is itself a facade since 2026-11-30 (CI-1): it
re-exports every name, private ones included, from six flat modules split by
subject — `hw_probe.py` (`_run`, `_read_int`, `HardwareError`: the leaf),
`hw_pci.py` (lspci: GPUs, slot functions, `vfio_ids_for_slot`), `hw_block.py`
(sysfs block devices: PCI address, size, host root), `hw_nvme.py` (passthrough
NVMe selection), `hw_cpu.py` (topology, `isolation_plan`), `hw_smbios.py`
(DMI). Import through `hardware`, as callers and suites do: a test double
assigned on `hardware.<name>` only intercepts callers that look the name up
there, and `hardware.DMI_ROOT` is a copy — `hw_smbios.DMI_ROOT` is the one
`host_smbios()` moves.

**`domain.py` is REPAIRED, dated 2026-08-28 — measured, not inferred.**
`python3 domain.py xml`, run from `console/guest/`, now produces real domain
XML on this hardware (`main()` returns 0 and 5402 characters of XML — see
`test_windows_guest_production_domain.py`, which calls `main()` for real
instead of stubbing it out). The break this paragraph used to describe (an
`ImportError` at `main()`'s entry, because `HardwareError` had moved to
`console/hardware.py` without `domain.py` following) is fixed: `HardwareError`,
`passthrough_nvme()` and `pci_slot_functions()` are reached through `console/hardware.py`,
and `domain.py` reaches them with `sys.path.insert(0, str(HERE.parent))`
followed by `from hardware import HardwareError` (`domain.py:262-263`).

**The lesson that outlives the bug: that import is lazy on purpose — written
inside `main()`, not at module scope — and a lazy import lets `import
domain.py` succeed while calling `domain.main()` still fails.** That is
exactly why the break was invisible for a whole phase: every suite in the
aggregator imported the module (which worked) and called `domain_xml()`
directly with explicit keyword arguments (which never touches hardware
detection), so a green run said nothing about whether `main()` itself could
run. `test_windows_guest_production_domain.py` now closes that gap with one
assertion that actually calls `main()` end-to-end — the only one in the
suite that does. Keep the import lazy (the comment at `domain.py:259-261`
explains why: the test's own `sys.path` only carries `console/guest`, and a
module-scope `import hardware` would break every other test in the file) —
but never again let "imports cleanly" stand in for "runs cleanly" when a
lazy import is involved; a suite that only imports proves nothing about the
function that does the importing.

**A test double MORE PERMISSIVE than production hides the disagreement it
should reveal (2026-08-28, third occurrence on this project).** `build_run()`
started calling `runner(build_cmd, env=env)`; `guest_steps.default_runner`
grew the parameter, and so did the bench double (`FakeBuildRunner.__call__(self,
argv, *, env=None)`) — but `console/hooks/activate.py`'s `classifying_runner`,
**the only runner production ever uses**, did not. Measured: `TypeError`,
classified as a "panne" at the `build` step, so `activate` died at the third of
its five steps and neither the `TMPDIR` fix nor the qemu `chown` ever ran —
with all 33 suites green. Two rules came out of it. (1) `classifying_runner`
now forwards `**kwargs` blind: it adds nothing to the call, it only re-labels
the exception, so the next parameter cannot reproduce this. (2) The corpus now
drives the **production runner itself** through the `build` step
(`test_console_activate.py`, with a fake *interpreter* standing in for
`python`, never a fake runner) — that seam had no assertion at all, which is
exactly how the defect crossed it.

**A TEST DOUBLE THAT SATISFIES A PRECONDITION PRODUCTION CANNOT SATISFY MAKES
A SAFETY GUARD GREEN IN TEST AND INERT IN PRODUCTION (2026-09-05).** The worst
form of the previous entry, and the only one that can cost 363 GB.
`guest_wipe_guard.refuse_implicit_wipe()` exists to stop a `--disk-mode wipe`
reached *by omission* from recreating the whole partition table — on this host
one disk carries both `C:` and the games partition `D:` (Steam library, the
logged-in session, `shortcuts.vdf`, `D:\Emulation`, and
`D:\state\apollo\credentials`, the Apollo pairing root). It decided with
`domain_matches_disk()`, which resolves the disk through `/sys/block`. **The
console's disk is bound to vfio-pci — the point of the passthrough — so it has
no `/sys/block` entry at all**, `pci_address_for_device()` returns `None`,
the match reads `False`, and the guard returned silently. Measured on the real
host with a bench (real read-only `virsh`, real `/sys/block`, a runner raising
a sentinel before any subprocess): an activation with **no** `--disk-mode` was
**not** refused. Twenty-four suites were green throughout, the guard's own
among them, because every test injected a `pci_address_of` double returning the
address unconditionally — and the test's comment *described* the vfio problem
before neutralising it in the fixture, which reads on review as if the case had
been handled. The guard's own docstring named the trap and then depended on the
very lookup it said was impossible. **Three rules.** (1) When a guard's
predicate can answer "cannot tell", that is a THIRD outcome, never folded into
"no" — `disk_pci_identity()` now returns `None` distinctly, and only a disk
*proven* different lets a wipe through; doubt is the normal state here, not the
exception. (2) A guard reachable only from the `run()` side is bypassed by its
own step's `already_done()` shortcut — `refuse_implicit_wipe()` is called from
`build_done()` first, because a stamped ISO built from mode-less answers *is*
an erasing ISO and re-validates its own fingerprint. (3) **Every guard needs at
least one test driving the REAL resolver**, not only the double that answers
correctly; keep the double for the nominal case, never as the only path.

**AND A DEAD INFORMANT IS NOT AN ALIBI — settle the doubt with a fact, not a
policy (2026-09-05).** The same guard used to return silently whenever
`defined_xml()` answered `None`, reasoning that an unreachable libvirtd proves
nothing. True of the *daemon*, false of the *question*: a domain's persistent
definition is a **file**, `/etc/libvirt/qemu/<name>.xml`, present whether or not
anything is running to serve it (measured: `virsh uri` → `qemu:///system`, no
`LIBVIRT_DEFAULT_URI`, no `uri_default`, no session tree; `Windows.xml` there at
9188 B). So the choice was never binary between "refuse on a dead daemon" and
"don't block a fresh install": **daemon mute + definition on disk → refuse**
(a console is there, only the ability to read it is lost); **daemon mute + no
definition → pass** (plausibly fresh machine). Match the name **exactly** — libvirt
leaves `Windows.xml.backup-*` next to the real file, and a prefix test would
read a backup as a definition. Three limits are now written **in the docstring**,
which is what the previous version lacked: system scope only (a
`qemu:///session` host must inject its own reader); it proves EXISTENCE, never
IDENTITY (no daemon ⇒ no XML ⇒ it can refuse a disk the defined console never
used — one explicit answer against a lost games partition); and a console
installed then `undefine`d is invisible to it. Corollary for tests:
`definition_on_disk` is injected everywhere as "absent", or the suite would
conclude from whatever VMs exist on the machine running it — and would go red on
the reference host itself.

**A guard whose printed remedy is unreachable teaches people to bypass it
(2026-09-05).** The same refusal told operators to answer `--disk-mode rebuild
--target-disk-verified`, while `console/wizard.yaml` collected **neither** key
— so the only way out was hand-editing the answers file. Both questions now
exist; `disk_mode` is a **required `choix` with NO default**, deliberately: a
default is not a statement, and defaulting it to `wipe` would have made the
answer "explicit" for `guest_wipe_guard.requested_disk_mode()` and silenced the guard for everyone.

**A HIBERNATED CONSOLE IS `shut off` — `domain_up()` cannot tell it from a
machine that never booted (2026-08-28).** The whole energy strategy rests on S4
(`vm-idle-shutdown.sh` runs `shutdown /h /f`), and `virsh start` *resumes* that
session. That is why the old boot-key assist was gated on the domain carrying
both install media. Since 2026-11-30 (next entry) the `start` step sends no
key at all, so the question is gone with it.

**BOOT ONCE, NO KEYPRESS — never time a keystroke against firmware
(incident 2026-11-30 ~20:20, C7 rebuild on the production console).** The
`start` step used to send 12 `KEY_ENTER`, one a second, to answer the LTSC
medium's "Press any key to boot from CD or DVD......". On a rebuild they
missed it: the prompt timed out, OVMF fell back to its setup UI, and the
remaining ENTERs opened its language menu; recovery was by hand. Why OVMF
showed its UI instead of booting the old Windows still on the NVMe is in
edk2's `OvmfPkg/Library/QemuBootOrderLib`: once QEMU passes a `bootorder`
(any `<boot order>`), `BootOrderComplete()` drops and `PruneBootVariables()`
**deletes** every PCI-rooted option it does not match, at every boot, and
does so before BdsDxe reads `BootNext`. The cause was the keystroke itself,
so the fix removes it:
1. **`medium` step (`boot_medium.py`)**: a qcow2 overlay of the medium copy
   in which the El Torito UEFI image (sector 536 on the LTSC medium, verified
   byte-equal to `efi/microsoft/boot/efisys.bin` before writing) is replaced
   by Microsoft's `efisys_noprompt.bin` from the same medium. Not a
   remastered ISO: the medium is UDF-only (`xorriso -indev` sees README.TXT
   alone) and `install.wim` is 4.3 GB. Not the copy patched in place: a
   domain defined by an older version boots that copy with order 1.
2. **Template**: NVMe `<boot order='1'/>` in both shapes, the overlay `2`.
3. **`domain.py define`** then writes the fresh varstore itself
   (`guest/boot_once.py`, python3-virt-firmware): the Secure Boot template +
   `Boot0099` = `PciRoot(0x0)/Pci(0x1F,0x2)/Sata(unit,0xFFFF,0x0)` read back
   from `virsh dumpxml --inactive`, + `BootNext=0x0099`. UEFI deletes
   `BootNext` before using it, so Setup's reboots follow BootOrder: the disk.
   The medium keeps order 2 because an unmatched PCI option would be pruned
   before `BootNext` is read; it also lets a blank disk fall through to Setup.
4. `DomainProbe.domain_defined()` counts the install shape as done only once
   the varstore exists — a `define` whose seeding failed is replayed.
**Bench, 2026-11-30, this host's OVMF 2025.02-8+deb13u1 (secboot code + MS
varstore), a read-only copy of the real LTSC medium, an emulated NVMe whose
ESP holds a signed loader (the rebuild shape)** — `console/tests/bench_boot_once.py`,
which runs the package's own `build_boot_medium()` / `seed_varstore()`, passes
with both Debian's QEMU and `/opt/qemu-anti-detection`: serial shows `BdsDxe:
starting Boot0099 "Windows install medium" from PciRoot(0x0)/Pci(0x1F,0x2)/Sata(0x1,0xFFFF,0x0)`
first, and after a QMP `system_reset` the NVMe option first. Left running with
no key sent, the same first boot reaches the "Windows 11 Setup" window
(within 7 min on the loaded host; the prompting medium answered by hand took
4). With an unbootable disk, the reset falls through to the medium and Setup
starts again — the residual below. Booting `cdboot_noprompt.efi` or
`bootmgr.efi` straight from the UDF tree (OVMF exposes it as
`VenMedia(C5BD4D42-...)`) does NOT work — they need the El Torito device —
and a short-form `\efi\boot\bootx64.efi` path resolves to the El Torito FAT,
i.e. the prompting `cdboot.efi`. `virt-aa-helper --dryrun` emits read rules
for both the overlay and its backing file. **Unproven**: libvirt itself
(accepting the pre-seeded varstore, DAC labelling of the backing file), the
passthrough NVMe, the TPM, and Setup's own first reboot through to `ready`.
**Named residuals**: (a) a host crash after the first boot but before Setup's
first reboot leaves `BootNext` consumed, so a rebuild then boots the old
Windows; (b) until `ready` redefines the domain without media, any boot where
the disk does not boot re-enters unattended Setup (in wipe mode, a
repartition) — the prompt used to block that; (c) why the twelve ENTERs
missed on 2026-11-30 was never established, and no longer matters to this
path. Do not deploy while an install is running: its old-shape domain names
the raw copy, reads as half-defined, and `define` would refuse. Suite: `test_console_boot_once.py`.

**A FRESH VARSTORE MUST TRUST WHAT THE KEPT ESP IS SIGNED WITH (field,
2026-11-30 21:30, C7 rebuild, before #109).** Debian's `OVMF_VARS_4M.ms.fd`
enrolls only the 2011 Microsoft keys (PK and KEK: Debian's own key + "Microsoft
Corporation KEK CA 2011"; db = "Windows Production PCA 2011" + "UEFI CA
2011"). The old production varstore also had "Windows UEFI CA 2023",
"Microsoft UEFI CA 2023" and "Microsoft Option ROM UEFI CA 2023" in db (KEK
still 2011 only: Windows cannot update a KEK signed by someone else's PK) and
Windows Update had moved the ESP's `bootmgfw.efi`/`bootx64.efi` to the 2023
CA. A rebuild keeps that ESP: OVMF refused both loaders ("Boot From File"
returned to the menu, then "No bootable option or device was found").
Recovered by restoring the old varstore. The 2011 CAs expire in 2026, so
wipe mode will hit the same thing once the media move to 2023. **Fix:
`guest/secureboot_keys.py`**, called by every `seed_varstore()`: adds KEK
"Microsoft Corporation KEK 2K CA 2023" and the three 2023 db CAs, and
replaces dbx with Microsoft's `dbx_x64.efiauth2` (291 hashes: production's
dbx minus OVMF's placeholder). All five objects come from
`microsoft/secureboot_objects` at 3d762aec, are vendored in `guest/secureboot/`
and pinned by sha256; the result is checked by fingerprint. `domain.py
define` now writes the varstore after every define that finds none, not only
the install one (`key_fresh_varstore()`); an existing varstore (the
`--keyed-varstore` steady-state redefine) is never rewritten. **Bench, this
host's OVMF:** a loader signed only by Microsoft UEFI CA 2023 (Debian's shim
with its 2011 signature stripped by `pe-addsigs --replace`) got `Access Denied`
→ "No bootable option" from the raw template (the field symptom), and `starting
Boot0001` from the keyed varstore. `bench_boot_once.py` with the keyed varstore
(dbx included) still reaches "Windows 11 Setup" from the LTSC medium.
Suite: `test_console_secureboot_keys.py`.

**THE 2026-08-28 IDENTITY FIX WAS ITSELF INERT IN PRODUCTION (found 2026-10-08).**
`domain_defined()` checks the passthrough disk's PCI address against the
domain's `<hostdev>`, but it resolved the `dedicated_nvme` answer through
`/sys/block` — the same lookup the 2026-09-05 entry above calls impossible once
vfio-pci owns the disk. So on every activate after the install (the disk is
bound from the first boot) it read "not done", and the next step was
`define --replace` over the working console, stopped only by
`guard_fresh_varstore()`. The 2026-09-05 fix moved the wipe guard to the
three-way `disk_pci_identity()` but left this caller on the folded answer,
where "cannot tell" is a safe "not done" — safe for the guard's question, a
permanent replay loop for this one. **Fix: resolve records the address it
resolved as a fact**, `dedicated_nvme_pci = {device, address}`, next to
`dedicated_nvme_size_bytes`; `console/nvme_identity.py::dedicated_nvme_identity()`
reads sysfs first ("now beats then") and falls back to the fact **only for the
answer it was measured from**, so a later `nivuus answers console
dedicated_nvme=…` is never vouched for by a stale address.
`refuse_implicit_wipe()` deliberately keeps the live-only identity: there a
fact could only ever *open* a wipe, and doubt must keep refusing.
`test_console_nvme_identity.py` drives the REAL resolver against a `/sys/block`
without the disk, and was proven red with `hw` dropped from the
`domain_matches_disk()` call. **Not covered: a host where `console` was adopted
rather than installed** — no resolve ever ran there, so it has neither this
fact nor the size one, and `plan_steps()` refuses at `guest_disk.disk_bytes()` before any
step (measured on the reference host 2026-10-08: `cannot read the size of
/dev/nvme1n1`). Replaying `activate` on such a host needs those two facts
recorded first; the engine has no command to do that yet.

**A REDEFINED DOMAIN IS NOT A RESTARTED ONE: every media question reads the
PERSISTENT definition (incident 2026-11-30 ~22:51).** `guest-ready-watch.py`
read PROVISION.done B5, redefined the domain media-less and deleted the answer
ISO, but the guest kept running from its install boot, so `virsh dumpxml
Windows` (the LIVE XML) still named `windows-source.iso` and
`nivuus-unattend.iso` (qemu even kept the deleted ISO open) while `dumpxml
--inactive` named neither. A `nivuus update console` (1.25.11 → 1.25.19) landed
in that window. `DomainProbe.defined_xml()` read the live XML, so the steady
console looked like an install domain: `build` wrote the answer ISO (product key,
two passwords) back to disk, `medium` built the overlay, and `define` replayed
`domain.py define --windows-iso … --unattend-iso … --replace`, refused only by
`guard_fresh_varstore()` (the varstore exists) — and the operator saw only
"domain.py exited with status 1". The rollback to 1.25.11 replayed the same
predicates; the guest-ready timer, re-armed by the failed activate, also read
the live XML, redefined again and unlinked the ISO the rollback had just built,
hence "could not hand nivuus-unattend.iso to the qemu user: No such file". **No
predicate changed in 1.25.19**: the trigger was host state, the window lasting
from the media-less redefinition until the guest's first power cycle. Fixes:
`defined_xml()` reads `dumpxml --inactive`; the watch's media questions read
`guest_ready_domain.query_definition()` (find_guest_ip stays live: the running
MAC); `build_done()` asks `answer_iso_consumed()` FIRST, so a steady console never
gets an answer ISO, even over a stale leftover; `default_runner` captures the
child's stderr (to a file), passes it through and folds its tail into the refusal,
since the engine keeps only the hook's last stderr line. Suite:
`test_console_steady_guest.py`, built on that day's domain XML (sanitised) with a
fake virsh that answers live and `--inactive` differently — a fake keyed on the
subcommand passes whichever one the code reads. Named residuals: an unreachable
libvirtd with the ISO absent still reads "build" (define then fails anyway); the
watch re-runs `define --replace --keyed-varstore` on every re-armed READY tick.
