# Installer: the console package and its host-side lifecycle

**`install.sh` is gone (2026-08-27).** Five of its seven blocks were VM
setup and now live in the `console` package (`console/nivuus-package.yaml`
plus `console/hooks/`); the thermal block became an ordinary
`install-engine` feature. The `NIVUUS_DIR` / `NIVUUS_IN_CHROOT` /
`NIVUUS_ISOLCPUS` / `NIVUUS_VFIO_IDS` env plumbing existed only to make that
script runnable inside a chroot and went with it.

**`console/` is the first Nivuus package, and it is deliberately ordinary.**
It declares `tier: platform`, claims `gpu` and `nvme` exclusively, and
requires the `iommu`, `gpu-discrete` and `nvme-dedicated` capabilities. Two
things about it are easy to break:

* **`vm-cpu-partition.sh` MUST be deployed under `/etc/libvirt/hooks/`**, and
  `console/hooks/install.py` does so. The libvirtd AppArmor profile grants
  `/etc/libvirt/hooks/** rmix`, so hooks run *inheriting* that profile, which
  allows exec of `/bin`, `/sbin`, `/usr/bin` and `/usr/sbin` — but **not**
  `/usr/local/sbin`. Installed there instead it dies at VM start with a
  misleading `bad interpreter: Permission denied` and no DENIED line in dmesg.
* **`nivuus-cpu-mode@{gaming,idle}.service` is a public contract of this
  repository.** The thermal policy stays here (it is a host policy), but its
  modes are driven by the package's libvirt hooks. The package calls the unit
  if it exists and does nothing if it does not — which is what lets it install
  on a Debian that has never seen this installer.
* **The `dedicated_nvme` ANSWER chooses the passthrough disk; the host-root
  exclusion is only an assertion on that choice.** Getting this backwards
  broke the package's primary path outright: a selector that picks "the NVMe
  not backing the host root" has nothing to work with on a live ISO — the
  root is the live image, `findmnt -no SOURCE /` says `overlay`, no PCI disk
  backs it — so it refused on *every* machine with `host root not
  identified`. Hardware checks run on an already-installed host pass happily
  and prove nothing about it. `select_passthrough_nvme()` therefore takes
  `host_addresses=None` as "the assertion does not apply", never as a
  refusal, and only falls back to auto-selection when no answer was given.
  The engine adds the one check the package structurally cannot make —
  `plan_packages()` refuses a `disque` answer naming the **install target**,
  because a hook receives `hw` and its own answers but never the install
  config.
* **`console/hooks/install.py` now places the whole host-side lifecycle**
  (2026-08-28, tasks 1-4 of `2026-08-28-console-cablage-hote`): the libvirt
  dispatcher, the two GPU hooks, the `rules.sh` pair, `vm-cpu-partition.sh`,
  the two versioned CPU wrappers (copied, never generated: the heredocs they
  replaced dropped `systemctl start nivuus-cpu-mode@{gaming,idle}.service`,
  which this file calls a public contract two paragraphs up, leaving it
  honoured by nobody), four host scripts (`vm-wake-gate.py`,
  `handle-vm-start.sh`, `winvm`, and `vm-idle-shutdown.sh`), six systemd
  units plus their shared no-start-limit drop-in copied into two `.d/`
  directories, and `retro.json`. `console/hooks/activate.py` is no longer a
  stub: it arms three of those six units (the two wake sockets and the
  idle-shutdown timer) with a symlink into their `.wants/` directory, then
  — only when `--root` is `/` — reloads systemd and starts them, tolerating
  failure. **That start is not a nicety**: the activation unit is
  `WantedBy=multi-user.target`, so it runs after `sockets.target` and
  `timers.target` are already reached; the links alone would leave the wake
  sockets silent and the timer stopped until a *second* reboot, with the
  stamp file already claiming success. The
  three hugepage hooks (`00-set-hugepages.sh`, `00-hugepages-fix.sh`,
  `hugepages-reset.sh`) were **deleted**, not deployed — the hugepage pool is
  already set declaratively: `console/hooks/resolve.py` computes it from host
  RAM and returns it as the `platform` event's `hugepages-mib` (the manifest
  declares no such key), and `install-engine/steps/packages.py` writes
  `vm.nr_hugepages` into `/etc/sysctl.d/60-nivuus-packages.conf`. So
  deploying them would have done nothing; documenting
  them as "to be wired" had already misled the README once. The one thing
  still missing: **`vm-idle-shutdown.sh` was never versioned anywhere before
  this plan** — same class of gap as `handle-vm-start.sh` before
  2026-08-24, a script that existed only deployed on the production host.
  Both are now source in `console/host/`. **At that point (tasks 1-4) the
  console was still not functional from an install alone**: `activate`
  armed only the wake/idle units and could manage a `Windows` domain if one
  already existed, not create one.

* **The console runs an anti-detection QEMU, not Debian's (2026-09-15, owner's
  decision, reversing the 2026-08-22 framing that refused hypervisor masking).**
  `console/host/qemu-anti-detection/build-qemu.sh` builds upstream QEMU 10.2.2
  with the vendored zhaodice/qemu-anti-detection patch into
  `/opt/qemu-anti-detection` (never `/usr/local`, which would shadow the
  packaged binary for libvirt's own probing); `console/qemu_build.py` is the
  Python side (prefix, stamp `qemu=<ver> patch=<sha256>`, predicate) and wires
  it as the `qemu` step of `guest_steps.plan_steps`, **before `define`**,
  because libvirt validates the `<emulator>` binary at define time. The
  generated domain carries `<kvm><hidden/>`, `hypervisor` disabled and a
  `vendor_id`, with the host's own SMBIOS. Three traps, all measured on the
  production host that day: (1) **two AppArmor site files are needed, not
  one** — libvirtd itself probes the binary as `libvirt-qemu` and its profile
  execs `/usr/bin/*` only, so `virsh define` dies with *Failed to probe QEMU
  binary … Permission denied* and no DENIED line; `local/usr.sbin.libvirtd`
  (`PUx`; a live host needs `apparmor_parser -r`, which `activate` runs
  on every activation of the running machine) covers that, and
  `local/abstractions/libvirt-qemu` (`rmix` + the datadir `r`) covers the VM
  itself; (2) **the upstream patch renames the virtio PCI vendor 0x1af4 →
  0x8086** and the virtio-win drivers then never bind: the guest boots and
  answers ACPI but its NIC sends nothing and the virtiofs shares vanish — the
  vendored patch drops that hunk, a test in `test_console_host_files.py`
  keeps it dropped, and `host/qemu-anti-detection/README.md` records the
  provenance (upstream commit `2750c86`, 2026-04-18); (3) the emulated VGA
  keeps showing the boot logo once Windows moves to the NVIDIA display, so a
  `virsh screenshot` proves nothing about whether the guest is up — the tap
  interface's `rx_packets` and an ACPI shutdown answered in seconds do.
  Build deps are declared in `nivuus-package.yaml`'s `apt` list; the build
  takes ~8 min on this host and is skipped on every later activation.

* **`activate` now builds and starts the guest too — phase 2d, plan
  `2026-08-28-console-activate-invite`, done 2026-08-28.** `install` places
  two more units (`nivuus-guest-ready.service`+`.timer`, eight total) and a
  new script, `guest-ready-watch.py`; `activate` arms four of the eight
  (adding the guest-readiness timer to the three above), then runs
  `console/guest_steps.py`'s five ordered steps (seven since the `qemu` and `medium` steps;
  see "Where the guest-build code lives" below) — write the three 0600
  secrets, fetch the offline payload, build the unattended ISO, `domain.py
  define` with **both** install media (the official Windows medium, which
  boots, plus the just-built answer ISO, which does not), and one `virsh
  start` — each skippable on its own `already_done()` observation, and each
  failure classified into one of three causes (a refused input, a libvirt
  hook refusal at `start`, or an unnamed command failure) by
  `console/hooks/activate.py`'s `classify()`. **`activate` returns as soon
  as `start` succeeds — it does not wait for Windows Setup to finish.**
  `nivuus-guest-ready.timer` (2-minute period, self-stopping) is what says
  the real outcome: it polls `virsh domstate` and reads a version-stamped
  marker file over WinRM (`C:\nivuus\state\PROVISION.done`, written by
  `provision/99-marker.ps1` as its last act, checked against `payload.py`'s
  `PROVISION_VERSION` so a rebuilt disk's PREVIOUS run's marker never reads
  as ready). **A reachable WinRM port (5985) is NOT the readiness signal —
  this file said so until 2026-08-28, and that stale claim caused the whole
  redesign this bullet documents**: since 2026-08-26 `provision/00-bootstrap.ps1`
  opens 5985 at the FIRST provisioning stage, deliberately, so a reachable
  port only ever proves the guest is alive enough to accept a command, never
  that provisioning finished. The timer logs
  `not_started`/`installing`/`failed`/`ready`; `failed` is immediate when the
  guest wrote a current `C:\nivuus\state\PROVISION.failed` (stage and error
  logged) and otherwise follows the 2h timeout, and since 2026-11 it no longer
  stops the timer: it re-checks every 30 min so a late `PROVISION.done` is
  still followed by the redefinition. A `PROVISION.failed` is stale once a
  later `provision.started`, a later stamp of the stage it names, or a later
  `PROVISION.done` exists (`guest/provision_state.py`, which also parses the
  one WinRM read of `C:\nivuus\state`). `outdated` (2026-11-30) is terminal:
  a finished marker of an OLDER version on a domain with no install media
  means no installation is running, so the watch says so once and stops,
  never redefining - before, every `nivuus update console` re-armed the
  timer on the B1 production guest and it reported a three-month-old NVIDIA
  failure, then would have reported FAILED forever (debt C7). On `ready` it
  redefines the domain **without** either install medium
  (`domain.py define --replace --keyed-varstore`), stopping the timer only
  once that redefinition itself has actually succeeded, so a transient
  failure there is retried rather than leaving the media attached forever.
  `console/guest/` and `domain.py` are no longer merely "already inside the
  package" — `activate` now drives both.
  **Named residuals, not silently accepted**: (1) `--replace` on `define`
  is a real risk on a host where `Windows` is already the production VM —
  `guard_replace()`/`guard_fresh_varstore()` remain the backstop, not a
  substitute for an operator's own judgment; (2) the boot sequence of an install (since 2026-11-30, see
  "Boot once, no keypress" in [console-activate-lessons.md](console-activate-lessons.md))
  is proven on a bench OVMF with the real LTSC medium — first boot via
  `BootNext` into Setup with no key, a reset then boots the disk — but
  never through libvirt on the production domain, never onto an NVMe passed
  through as PCI, and never through Setup's own first reboot; (3) a `windows_iso` answer given as a URL is never
  fetched — `media_identity()` only `stat()`s a local path, the wizard's own
  label still says otherwise, and downloading 5 GB with resume/integrity
  was deliberately left out of scope; (4) CLOSED 2026-11-30 — the `payload` step's
  `already_done()` now asks `build.py`'s own completeness question
  (`payload.missing_binaries`, same retro decision) plus the pinned names;
  (5) CLOSED 2026-11-30 — the retro wheel is the nivuus/retro release
  pinned in `pinned_installers.RETRO_WHEEL`, no longer a `/opt/retro`
  checkout nothing installs; (6) the WinRM
  password-file path `guest-ready-watch.py` passes to `winrm_exec.py`
  (`GUEST_PASS_FILE`) is deduced from reading `guest_steps.py`'s own
  `secrets` step side by side with it, never measured against a real guest
  — running one is exactly what this whole chain is forbidden from doing.
  **None of this chain has ever run for real** — every step is proven
  against a fake `virsh`/filesystem, never on the reference host, because
  starting `Windows` there detaches the GPU from the host. The host-specific
  constants this paragraph does NOT re-litigate (hard-coded GPU PCI address,
  the wake path's wrong bridge, `/opt/nivuus/…` paths, the missing `winrm`
  client) are unchanged and stay documented in `console/README.md`'s
  **Limites connues** — a separate, still-open item.

* **`agent.exe` belongs to `desk`, and the answer ISO is deleted once consumed
  (2026-11-16).** The package tracks no agent binary and pins no sha256:
  `console/desk_agent.py` reads what `desk` publishes under
  `/opt/nivuus/desk/agent/` (`agent.exe` + `agent.manifest.json`, manifest
  written last) at the moment a payload is staged, verifies the binary
  against the manifest, and refuses everything in between — `desk` installed
  with nothing published is an error, `desk` absent is an explicit skip
  (`config/agent.psd1` `Enabled = $false`, read by stages 40 and 99). The
  `payload` predicate compares the staged manifest with the published one, so
  a `desk` update restages the agent at the next `console` activation with no
  ordering between the two updates. **Not covered: first boot** — the
  activation units are unordered, so `console` can reach `payload` before
  `desk` has published, fails by name and retries at the next boot. Contract
  fixture shared with `nivuus/desk`:
  `console/tests/fixtures/agent-publication-contract.json`, pinned by sha256
  on both sides. Separately, `guest-ready-watch.py` now deletes
  `nivuus-unattend.iso` (product key, two passwords, owned by the qemu user)
  right after the media-less redefinition succeeds — its path is read from
  the domain's own XML before redefining, a failed deletion is remembered in
  the state file and keeps the timer running — and `guest_build_step.ImageBuild.build_done()`
  reads a media-less PERSISTENT definition (`dumpxml --inactive`) on the right
  disk as done, ISO or not, so nothing rebuilds it - not even while the guest
  still runs from its install boot (2026-11-30, see console-activate-lessons.md). `PROVISION_VERSION` was left at `B4`: the stage list did not
  move and a guest provisioned with an agent is identical.

* **`run-agent.ps1` has one source, and agent_sync owns `C:\nivuus\agent`
  (2026-11-30).** The production launcher had been edited by hand on
  2026-08-29 (desk lots 10B/10C: port 3445, `AGENT_VM`/`AGENT_SECRET`,
  `SUPERVISEUR=1`); the asset still said port 8080 with no identity, so no
  provisioning could reproduce it. The launcher is now code only: it reads
  `agent-env.psd1` beside it (`SignalingUrl`, `AgentVm`, `AgentSecret`), which
  `console/agent_identity.py` renders from desk's `/etc/nivuus/desk.env`
  (`PLATEFORME_PORT` + the enrolment desk's activate appends). The build puts
  it in the answer ISO next to `secrets.psd1`; `agent_sync.py` delivers a
  BUNDLE (binary + launcher + data, `guest/agent_bundle.py`) through
  `update-agent.ps1`, which swaps every changed part in one transaction and
  rolls them back together. The launcher is managed only once desk has
  enrolled the agent (never a port-only file over an enrolled guest), and a
  hand-edited launcher waits for one `agent_sync.py --adopt`, like a foreign
  binary. Retention is the same script's: any `<part>.<suffix>` but
  `.previous`/`.rejected` is removed after a healthy pass or by `-Prune`
  (pattern pinned equal in Python and PowerShell); `--dry-run` lists it.
  The secret never travels on a command line nor in guest output (the probe
  only hashes `agent-env.psd1`); staged 0600 on the root-only share
  directory and unstaged after the call. The health probe cannot tell a wrong
  secret from a right one unless the platform closes the connection.

* **One agent_sync pass at a time on the host (2026-11-30).** The unit (its
  path unit after `nivuus update desk`) and a hand-run pass overlapped in
  production: both staged the same content-addressed
  `.nivuus-agent/agent-<sha256>.exe`, `update-agent.ps1`'s guest mutex
  deferred the second, whose `finally: unstage` deleted the first one's
  binary mid-transaction (`RESULT refused Cannot find path`), held for the
  boot. A guest-side lock never protects host-side shared files. Every pass
  now holds a non-blocking flock on `/run/nivuus/agent-sync.lock`
  (`guest/host_lock.py`, override `NIVUUS_AGENT_SYNC_LOCK`) around the
  whole pass; a pass that finds it taken touches nothing and says DEFERRED
  (exit 0; 1 for `--reject`, which no tick replays). Nothing else stages into
  `.nivuus-agent`. `smartmontools_sync.py` had the same stage/`finally`-unlink
  shape in `.nivuus-tools`; it now holds its own lock,
  `/run/nivuus/smartmontools-sync.lock` (override
  `NIVUUS_SMARTMONTOOLS_SYNC_LOCK`, deferred = exit 0). **One lock per
  syncer, not one per share**: the two stage in distinct directories and keep
  distinct state files, so a shared lock would only make a smartctl install
  wait behind an agent update for no file in common. A new syncer that stages
  on the share takes its own `host_lock.HostLock`.

* **The virtio-fs shares die at every wake from S4, and the host heals them
  (2026-11-30).** S4 ends QEMU, so the wake runs new `virtiofsd` processes;
  Windows resumes the old `virtiofs.exe`, which sends `FUSE_INIT` only from
  its service `Start()` (or a PnP arrival, never a power transition), so the
  new daemon never gets a session. Letters still listed but unreadable,
  services `Running`, no event. `guest/share_heal.py` + `nivuus-guest-share-heal.timer` (armed by
  `activate`, so `nivuus update console` alone reaches an already provisioned
  guest) probes each share with real I/O once per domain id and every 5 min,
  and restarts only the dead ones. `share-heal.ps1` travels inline over WinRM
  on stdin (see the next bullet). Debt C6 in `docs/console-dettes.md`.

* **No PowerShell script rides the guest's command line (2026-12-01).**
  pywinrm's `run_ps` sends `powershell -encodedcommand <base64 UTF-16LE>`
  through cmd.exe, capped at 8191 characters (~3 KB of script): the
  2026-12-01 `retro_sync.py --reinstaller-le-paquet` lost the witness write
  (28-line header + 11-line report, 8691 characters) with "The command line
  is too long." and exited 2 before the BIOS/scan/Steam phases. `winrm_exec.py
  ps` now sends a fixed bootstrap and feeds the script as base64 UTF-8 on the
  command's stdin (WinRM Send, 64 KiB chunks), keeping the -Command exit rule
  (last statement's `$?`) via a trailer; measured identical to `run_ps` on the
  guest for exit codes and stdout. Every caller (Guest, agent_sync, share_heal,
  guest_requirements, smartmontools, winvm, guest-ready) inherits it. `cmd`
  mode is unchanged: its callers send fixed-shape lines (paths, digests).

* **smartctl lives in the guest, because only the guest can read the console's
  NVMe (2026-11-30).** The disk is passed through and stays bound to vfio-pci on
  the host for its whole life, and the MQTT agent's `remote_disks` check runs
  `smartctl -j -a /dev/sda` over WinRM (through cmd.exe, so the bin directory
  must be on the guest's MACHINE Path). Measured that day: no smartctl in the
  guest, and `Get-StorageReliabilityCounter` reports only temperature and wear
  for this disk, so the native counters are no substitute. `/dev/sda` is right
  on Windows: it is `\\.\PhysicalDrive0`, which smartctl reaches behind
  stornvme.sys (smartctl(8), WINDOWS section), and the guest's disk 0 is the
  970 EVO Plus. smartmontools 7.5 is pinned in `guest/pinned_installers.py`
  (official GitHub release, signature checked against key
  `0C9577FD…FF3AEFF5`), so it is a required payload binary and a payload
  witness. ONE script installs it, `provision/assets/smartmontools.ps1`
  (`/S /SO x64,smartctl,drivedb,uninst,path /D=<dir>`, from the installer's own
  `installer.nsi`; idempotent on `smartctl --version` AND the registry Path):
  stage `38-smartmontools.ps1` runs it offline (never fails provisioning,
  `PROVISION_VERSION` B4 → B5), and `guest/smartmontools_sync.py` +
  `nivuus-guest-smartmontools.timer` (armed by `activate`) stage it with the
  installer on the Console share for a guest provisioned earlier. A confirmed
  pin is recorded in `/var/lib/nivuus/guest-smartmontools.json`, after which a
  pass touches nothing; a failed install is retried at the next domain id.

* **Where the guest-build code lives (split 2026-11-30, closes CI-1 for
  `guest_steps.py`).** `console/guest_steps.py` keeps `plan_steps()`, which
  validates the answers and wires the seven steps, and re-exports every name
  the hooks and suites import from it. The rest lives in flat modules under
  `console/` (never under `guest/`, whose `.py` files the fingerprint must
  classify). Each step family keeps its predicate next to its `run()`:
  `guest_step.py` (`Step`, `GuestBuildError`, `DOMAIN_NAME`, runner, virsh),
  `guest_disk.py` (disk size, GAMES partition), `windows_medium.py` +
  `iso_volume.py` (the medium's on-target copy and its ISO 9660 completeness),
  `guest_fingerprint.py` (fingerprint, stamp, input digests),
  `guest_secret_step.py`, `guest_payload_step.py`, `guest_build_step.py`
  (`ImageBuild`), `qemu_access.py` (qemu's owner and the three grants:
  media chowned, workdir `o+x`, and a traverse-only `u:<qemu uid>:x` ACL on
  any workdir ancestor that blocks qemu — `/var/lib/nivuus` is created
  first-come by several components under root's umask 027 and was 0750 on
  2026-11-30, so qemu could not open `windows-source.iso`; needs `acl`),
  `guest_wipe_guard.py` (disk modes, `refuse_implicit_wipe()`), and
  `guest_domain_step.py` (`DomainProbe`: `define`, `start` - no keystroke),
  `el_torito.py` + `boot_medium.py` (the `medium` step's no-prompt overlay),
  and `guest/boot_once.py` (the varstore's one-shot `BootNext`, called by
  `domain.py define`).
  **A new module under `console/guest/` is classified in
  `console/guest_build_inputs.py`**: `BUILD_INPUT_FILES` if it shapes the
  image, `BUILD_INPUT_EXCLUDED` with its reason if not.

* **Where the guest-ready watch lives (split 2026-11-30, closes CI-1 for
  `guest-ready-watch.py`).** `console/host/guest-ready-watch.py` stays the
  unit's entry point and keeps the decision: `classify()`, the state file,
  `stop_self()` and `main()`, where the timer stops on READY only once the
  media-less redefinition succeeded. It imports four modules beside it and
  re-exports their names: `guest_ready_domain.py` (virsh, neighbour table,
  TCP probe), `guest_ready_marker.py` (WinRM reads of the marker and the
  state directory), `guest_ready_media.py` (redefinition, answer ISO,
  OUTDATED test) and `guest_ready_package.py` (`DOMAIN_PY`, the package tree
  read at run time). **They are installed beside it in `/usr/local/sbin/`
  (`install.py`'s `HOST_MODULES`, mode 0644)**: a module left out of that
  table is an ImportError at every timer tick. `test_console_install.py`
  derives the set from the entry's imports and imports the installed copy in
  an isolated interpreter; `test_console_host_files.py` refuses any
  `host/*.py` no table places.

* **Where the payload fetcher lives (split 2026-11-30, closes CI-1 for
  `fetch_payload.py`).** `console/guest/fetch_payload.py` keeps the CLI
  (`main()`), `plan_downloads()`, the desk-agent staging and the retro
  wheelhouse, and re-exports every name moved out of it. `payload_fetch.py`
  holds `fetch()` (one download, its pinned-digest check, the TOFU manifest),
  the leaf `smartmontools_sync.py` uses; `virtio_payload.py` the virtio-win
  ISO and its two drivers; `winget_payload.py` the winget pin, its x64
  frameworks and its version witness. All three are in `BUILD_INPUT_FILES`:
  they hold what `fetch_payload.py` used to, so the split itself moved the
  guest ISO fingerprint once.
