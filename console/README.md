# console — la console de jeu Windows, en package Nivuus

This directory is a **Nivuus package** (`nivuus.dev/v1`): the installer
engine discovers it, offers it in the wizard, and installs it through the
same three phases any third-party package goes through. It is not special —
that is the point. If the API were not enough for this, it would not be
enough for anyone.

| Phase | What it does |
|---|---|
| `resolve` | Read-only. Derives `vfio-pci.ids` from the discrete GPU's PCI slot and the dedicated NVMe, `nohz_full` from the CPU topology, and the hugepage budget from host RAM. **Refuses**, with a reason, a machine with no discrete GPU or no properly isolated NVMe. |
| `install` | Places files on the target — exactly the list below, no more. |
| `activate` | Arms four of the eight systemd units `install` placed (the two wake sockets, the idle-shutdown timer, the guest-readiness timer) with a symlink into their `.wants/` directory, then reloads systemd and starts them, and reloads libvirtd's AppArmor profile so it picks up the rule `install` placed for the anti-detection QEMU. Then runs seven steps to build and start the Windows guest — write the three secrets, fetch the offline payload, build the unattended ISO, build the anti-detection QEMU the domain names as its emulator (`host/qemu-anti-detection/`, skipped once its stamp matches the vendored patch), build the no-prompt boot overlay of the Windows medium, define the libvirt domain with both install media (its varstore armed to boot the medium once), and issue one `virsh start` — each skippable when its own observation says it is already done. It **returns as soon as the VM has been told to start**; Windows Setup itself runs unattended for up to an hour afterwards, and only `nivuus-guest-ready.timer` says how it went. See below. |

## What `install` actually deploys

The full list, because a package README that over-promises is what the next
package author builds against:

| Placed on the target | Where |
|---|---|
| `host/libvirt/hooks/qemu`, the dispatcher | `/etc/libvirt/hooks/qemu` |
| `host/vm-cpu-partition.sh` | `/etc/libvirt/hooks/vm-cpu-partition.sh` |
| `host/libvirt/hooks/qemu.d/Windows/prepare/begin/bind-vfio-gpu.sh` | `/etc/libvirt/hooks/qemu.d/Windows/prepare/begin/bind-vfio-gpu.sh` |
| `host/libvirt/hooks/qemu.d/Windows/release/end/rebind-host-gpu.sh` | `/etc/libvirt/hooks/qemu.d/Windows/release/end/rebind-host-gpu.sh` |
| `host/libvirt/hooks/qemu.d/Windows/started/begin/rules.sh` | `/etc/libvirt/hooks/qemu.d/Windows/started/begin/rules.sh` |
| `host/libvirt/hooks/qemu.d/Windows/stopped/end/rules.sh` | `/etc/libvirt/hooks/qemu.d/Windows/stopped/end/rules.sh` |
| `host/libvirt/hooks/qemu.d/Windows/prepare/begin/10-cpu-confine.sh` | `/etc/libvirt/hooks/qemu.d/Windows/prepare/begin/10-cpu-confine.sh` |
| `host/libvirt/hooks/qemu.d/Windows/release/end/10-cpu-release.sh` | `/etc/libvirt/hooks/qemu.d/Windows/release/end/10-cpu-release.sh` |
| `host/vm-wake-gate.py` | `/usr/local/sbin/vm-wake-gate.py` |
| `host/handle-vm-start.sh` | `/usr/local/sbin/handle-vm-start.sh` |
| `host/vm-idle-shutdown.sh` | `/usr/local/sbin/vm-idle-shutdown.sh` |
| `host/winvm` | `/usr/local/bin/winvm` |
| `host/guest-ready-watch.py` | `/usr/local/sbin/guest-ready-watch.py` |
| `host/guest_ready_{domain,marker,media,package}.py` — the modules it imports (0644) | `/usr/local/sbin/` |
| `vm-trigger-47984.socket` + `.service`, `vm-trigger-47989.socket` + `.service`, `vm-idle-shutdown.service` + `.timer`, `nivuus-guest-ready.service` + `.timer` (8 units) | `/etc/systemd/system/` |
| the shared no-start-limit drop-in, copied twice | `/etc/systemd/system/vm-trigger-{47984,47989}.service.d/no-start-limit.conf` |
| the retrogaming answer | `/etc/nivuus/retro.json` |
| `host/apparmor/local-usr.sbin.libvirtd` — lets libvirtd probe the anti-detection QEMU | `/etc/apparmor.d/local/usr.sbin.libvirtd` |
| `host/apparmor/local-abstractions-libvirt-qemu` — lets every per-domain profile run it | `/etc/apparmor.d/local/abstractions/libvirt-qemu` |

The two CPU wrappers are **copied from the repository, not generated**. They
used to be heredocs inside `install.py` that called `vm-cpu-partition.sh` and
stopped there, dropping `systemctl start nivuus-cpu-mode@{gaming,idle}.service`
— a contract this repository declares publicly and deploys the host half of
(`install-engine/steps/features.py`), and which no code honoured while the
heredocs were what landed: a console started its VM without ever switching to
the gaming CPU policy.

`vm-cpu-partition.sh` lands under `/etc/libvirt/hooks/` and nowhere else —
the libvirtd AppArmor profile grants `/etc/libvirt/hooks/** rmix` but not
`/usr/local/sbin/*`, so a copy placed there dies at VM start with a
misleading `bad interpreter: Permission denied` and no DENIED line in dmesg.

The eight units are placed by `install` at mode `0644` and **not enabled** —
arming a `0.0.0.0` wake socket for a VM that does not exist yet would be
exposure with no counterpart. `activate` arms four of them afterwards (the
two wake sockets, the idle-shutdown timer, and the guest-readiness timer)
with a symlink into their `.wants/` directory; the two `vm-trigger-*.service`
units, `vm-idle-shutdown.service` and `nivuus-guest-ready.service` are never
enabled directly, they run via socket and timer activation.

The link is what makes the **next boot** correct; `activate` also reloads
systemd and starts the four units, because the unit that runs it is
`WantedBy=multi-user.target` and therefore fires *after* `sockets.target` and
`timers.target` have been reached — without the explicit start, the wake
sockets would not listen and the timer would not tick until a second reboot,
while the activation stamp already claimed success. That start is best-effort
(a failure is reported and the next boot still arms everything), and it is
skipped entirely when `--root` points somewhere other than `/`: driving the
installer's own systemd from a target root would be the wrong machine.

## What `activate` does to build the guest (phase 2d)

The libvirt hooks, the wake path, and the host scripts are all wired and
armed — with the host-specific constants listed under **Limites connues**
below. Beyond arming the four units above, `activate` runs
`console/guest_steps.py`'s seven steps in order (the list below omits `qemu`, described elsewhere), each guarded by its own
`already_done()` predicate so a re-run after a partial failure only replays
what did not finish:

1. **secrets** — write the three `0600` files (`windows-ltsc.key`,
   `windows-admin.pass`, `apollo-ui.pass`) `guest/build.py` reads its secrets
   from, never on argv.
2. **payload** — `guest/fetch_payload.py` fetches the offline driver/tool
   binaries and stages the agent the `desk` package published (see
   "`agent.exe` belongs to `desk`" below) — the one binary in the offline
   payload that is never downloaded, and absent when `desk` is not
   installed. It also stages **winget** (App
   Installer, pinned to `WINGET_VERSION`, with its offline licence and the
   three x64 frameworks mined out of the vendor's dependency zip): IoT
   Enterprise LTSC ships no Microsoft Store, and `provision/34-gaming-services.ps1`
   needs winget's `msstore` source to install **Gaming Services** — the Store
   package (`9MWPM2CQNLHN`) that GDK titles, Steam ones included, refuse to
   launch without. Gaming Services itself is the second thing the guest
   fetches online (after the retro emulators): the Store publishes no offline
   file, and a version frozen at build time is exactly the "Ensure
   GamingServices is up to date" failure, months later. A scheduled task
   (`gaming-services-refresh`, at logon +2 min and daily at 04:00, throttled
   to one real check per 20 h) replays the same command, because nothing else
   on a Store-less SKU will ever update that package.
3. **build** — `guest/build.py` renders the unattended ISO (answer file +
   payload), fingerprinted (medium identity, payload tree, answers, package
   code) so any change — not just a date — forces a rebuild.
4. **medium** — `boot_medium.py` builds `windows-boot.qcow2`, a qcow2
   overlay of the medium copy in which the UEFI El Torito image is
   Microsoft's own `efi/microsoft/boot/efisys_noprompt.bin`: the medium then
   boots Setup without "Press any key to boot from CD or DVD".
5. **define** — `guest/domain.py define` declares the libvirt domain with
   **both** install media attached: that overlay (the one that boots) and
   the ISO `build` just produced (the answer/payload medium Setup reads once
   running — not itself bootable). The NVMe has boot order 1, the medium 2;
   right after `virsh define`, `guest/boot_once.py` writes the fresh
   varstore with a UEFI `BootNext` to the medium, so the **first** boot —
   and only it — enters Setup, and every later boot (Setup's reboots
   included) takes the disk. `--replace` is added only when a domain is
   already defined, never blindly.
6. **start** — one `virsh start Windows`. No keystroke is ever sent.

**`activate` returns as soon as `start` succeeds — it does not wait for
Windows Setup to finish.** That install runs unattended for up to an hour.
A separate mechanism says how it went: `nivuus-guest-ready.timer` (armed
above, 2-minute period, self-stopping) polls `virsh domstate` and reads a
**version-stamped marker file over WinRM** —
`C:\nivuus\state\PROVISION.done`, written by `provision/99-marker.ps1` as
its very last act, checked against `payload.py`'s `PROVISION_VERSION` and
never by mere presence, since a rebuilt disk can still carry a *previous*
run's marker. **A reachable WinRM port (5985) is NOT the readiness signal —
this document said otherwise until 2026-08-28, and that stale claim caused
a full redesign of this timer.** Since 2026-08-26 `provision/00-bootstrap.ps1`
opens that port at the very first provisioning stage, deliberately, so a
later stage throwing still leaves a remote door open into the guest — the
port only ever proves the guest is alive enough to accept a command, never
that provisioning finished. The timer logs one of four states to the
journal: `not_started`, `installing`, `failed` (at once when the guest wrote
a current `C:\nivuus\state\PROVISION.failed`, named with its stage and
error; otherwise past a 2h timeout with the marker still absent or stale;
the watch then re-checks every 30 min instead of stopping), or `ready`. On
`ready` it also redefines the
domain **without** either install medium (`domain.py define --replace
--keyed-varstore`), so the next boot does not risk re-running Setup; the
timer only stops itself once that redefinition has actually succeeded, not
merely on `ready`, so a transient failure there is retried rather than
leaving the media attached forever.

**That regime redefinition used to feed a silent, permanent replay loop
(fixed 2026-08-28).** Once the guest is provisioned and redefined without
media, `activate`'s own `define` step re-runs on every later activation
retry — its predicate used to look only for the two install-media ISO
paths, which a regime domain no longer carries, so it read the domain as
"not done" and replayed `domain.py define` without `--keyed-varstore` (that
flag is guest-ready-watch.py's own escape hatch, never this step's), which
hit `domain.py`'s varstore guard *forever* — the varstore the earlier
media-carrying `define` created already exists — and refused with a remedy,
`virsh undefine Windows --nvram`, that would have **reinstalled Windows
over a console that already works.** `guest_domain_step.DomainProbe.domain_defined()` now
checks what actually identifies the domain: the passthrough disk's own PCI
address, read from the `<hostdev>`'s `<source>` element, never the ISO
paths alone (which are fixed regardless of which `dedicated_nvme` was
chosen — a changed answer used to leave a stale disk wired up unnoticed
too, the same predicate gap from the other side). A media-less domain that
already carries the right disk is now read as a **terminal, legitimate
outcome**, not work still to do.

**The readiness timer used to log "installation non demarree" every two
minutes, forever, on a console doing nothing wrong (fixed 2026-08-28).**
Most of a console's life is spent shut off or hibernated between sessions
— that is the nominal state, not an anomaly. `guest-ready-watch.py` now
logs the transition into "not running" once and stays silent for as long
as it holds, logging again only on a genuine transition (the guest started,
then stopped again).

**This chain has never run for real.** Every step is proven individually
against a fake `virsh`/filesystem (`test_console_guest_steps`) and the
readiness classification is proven the same way
(`test_console_guest_ready`) — but nothing here has actually built an ISO,
defined the production domain, or started it, deliberately: on the
reference host `Windows` is the production gaming VM, and starting it
detaches the GPU from the host.

Known gaps in this chain, named rather than hidden:

- **`--replace` on the `define` step is a real risk on a machine that
  already has a production VM.** `domain.py`'s `guard_replace()` still
  refuses to redefine an existing domain without `--replace`, and the step
  only adds it when one is already defined — but redefining `Windows` on a
  host where it is already the owner's VM discards a hibernated session.
  The guard is a backstop against an *accidental* redefinition, not a
  substitute for an operator choosing not to run this against that machine.
- **The first reboot inside Setup is unmeasured.** The reasoning holds — the
  test bench ran two full unattended LTSC installs with this exact shape of
  domain (both media attached, then redefined without them) — but the only
  thing standing between a normal install and a boot loop is the "Press any
  key to boot from CD or DVD" prompt on the operator-supplied medium itself,
  and the bench has never installed onto an NVMe passed through as a PCI
  device, only onto a disk image.
- **A `windows_iso` answer given as a URL is not fetched.** `media_identity()`
  only ever `stat()`s a local path; nothing in this chain downloads a
  multi-gigabyte ISO, which would need resume, integrity checking and free
  space accounting this phase did not build. Point it at a path that already
  exists on the target — see the wizard table below.
- **The `payload` step's "already done" check asks what `build.py` will
  require** (fixed 2026-11-30): `payload.missing_binaries()` with the same
  retro decision as `fetch_payload.py`/`build.py` (the `retro` answer, else
  the wizard's marker), plus the pinned artefacts by their pinned names and
  the desk agent desk publishes now. It does not re-verify digests —
  `fetch()` does that when the step replays. Before, a payload staged with
  retro off stayed "done" after the answer moved to retro on, and `build`
  refused on the missing retro files with nothing left to fetch them.
- **The retro wheel is a pinned nivuus/retro release** (fixed 2026-11-30):
  `pinned_installers.RETRO_WHEEL` (version, asset name, sha256), downloaded
  with the other `--retro` artefacts. Shipping a newer retro to a console
  therefore means bumping that pin in this package. `--retro-src <checkout>`
  remains as an explicit developer override; activate never passes it, and
  the next activation brings the payload back to the pinned release.
- **The WinRM password-file path is deduced from the pipeline, never
  measured against a real guest.** `console/guest_secrets.py` holds the one
  path `guest_steps.py`'s `secrets` step writes the admin password to, and
  `winrm_exec.py` (hence `guest-ready-watch.py`, `winvm` and
  `retro_sync.py`) and `build.py` default to it — reasoned from the code, not
  observed on a running install, since running one is exactly what this
  whole chain is forbidden from doing (see above). A `guest_workdir` answer
  other than the default is not followed: set `GUEST_PASS_FILE` then.

## The wizard's questions

Seven answers total; the first three predate this phase, the last four are
what it took to actually build and boot the guest:

| Key | Type | What it drives |
|---|---|---|
| `dedicated_nvme` | disque | the PCI device handed whole to the VM |
| `retro` | bool | whether `fetch_payload.py`/`build.py` stage RetroArch |
| `admin_password` | secret | the guest Administrator's password |
| `windows_iso` | texte | the official Windows medium — a **local path only** (see above); the wizard's own label still reads "chemin local ou URL", ahead of the fetch this phase does not implement |
| `ltsc_key` | secret | the LTSC product key baked into the answer file |
| `apollo_password` | secret | the Apollo streaming UI's password |
| `guest_workdir` | texte | where secrets/payload/the built ISO live, default `/var/lib/nivuus/guest` |

## `agent.exe` belongs to `desk`

`agent.exe` — the Windows agent of `nivuus/desk` — has **one owner, the
`desk` package**. `desk` builds it and publishes it in its own deployed tree,
next to a manifest it writes last:

```
/opt/nivuus/desk/agent/agent.exe
/opt/nivuus/desk/agent/agent.manifest.json   {"schema": 1, "file": "agent.exe", "sha256": …, "size": …, "desk_version": …}
```

This package carries no copy of it (the 20 MB binary once tracked under
`guest/payload/agent/` is gone, and so is the sha256 pinned in
`fetch_payload.py`). `console/desk_agent.py` is the single place that names
the location and reads the manifest; `guest/fetch_payload.py`,
`guest/build.py` and the `payload` predicate (`guest_payload_step.py`) all go
through it, **at the moment a payload is staged**:

| State on the host | What happens |
|---|---|
| `desk` not installed, nothing published | The agent is **skipped, and said so**: `fetch_payload.py` removes any `payload/agent/` left by an earlier run, `build.py` renders `config/agent.psd1` with `Enabled = $false`, stage 40 prints why and exits 0, stage 99 does not check the agent. A console without `desk` is a valid machine. |
| manifest present | The binary is verified against the manifest (size, sha256) before it is copied, the copy is verified again, the manifest is staged last. `build.py` refuses a staged `agent.exe` that is not the published one, writes the digest into `config/agent.psd1`, and stage 40 compares the file it copied onto `C:` with that digest. |
| anything else (`desk` installed with nothing published, a binary without manifest, an unreadable manifest, a hash mismatch) | **Refused by name.** Never a fallback to another binary. |

**Ordering.** Nothing of the agent lives in this package's tree, so
`nivuus update console` can neither lose nor revert it; and because the
`payload` predicate compares the staged manifest with the published one each
time it is asked, an agent republished by `nivuus update desk` makes the next
activation of `console` restage it. The only order this relies on is
"`desk` has published before a payload is staged". The engine guarantees it
for updates of an installed machine (the agent was published by an earlier
`desk` activation) but **not at first boot**: `nivuus-package-activate@.service`
orders nothing between packages, so `console`'s first activation can reach
the `payload` step before `desk`'s has published. It then stops with
"the desk package is installed but has not published its agent" and is
retried at the next boot (the activation stamp is only written on success).
Closing that gap needs `desk` to publish from its `install` hook — which
runs in dependency order, before any activation — from a binary prebuilt by
its release pipeline; that is not there yet.

The format and the path are a contract between two repositories:
`tests/fixtures/agent-publication-contract.json` is the same file in both,
pinned by sha256 in `tests/test_console_desk_agent.py` here and in
`tests/test_desk_agent_contract.py` there.

### A new release reaching a guest that is already provisioned

Provisioning copies the agent once. Later desk releases reach the running
guest through `guest/agent_sync.py`, run by `nivuus-guest-agent-sync.service`.
That service is triggered by a timer every 5 minutes, which is what
guarantees convergence, since the guest is hibernated most of the time. A
path unit on the manifest also triggers it, so a release lands at once when
the guest is up. The binary and `guest/update-agent.ps1` are staged on the
Console share (`/media/data/Console/.nivuus-agent`, which the guest sees as
`G:`). The script then runs in the guest as a single transaction:

1. Copy the binary to `C:` and verify that copy against the manifest.
2. Stop the `guacamole-agent` task and every `agent.exe`.
3. Swap the binary with `[IO.File]::Replace`, keeping `agent.exe.previous`.
4. Start the task, so the agent comes back in the logged-on session.
5. Probe its health. The supervisor must be alive and hold its connection
   to the `SIGNALING_URL` read from the live `run-agent.ps1`, and still do
   so after 60 s.
6. If the probe fails, or anything throws, roll back to
   `agent.exe.previous` and keep the failed binary as `agent.exe.rejected`.

`run-agent.ps1`, which carries the enrolment secret, is never touched.

When the pass cannot go ahead, it waits:

- The guest is off, hibernated, or not answering WinRM yet.
- Nobody is logged on yet.
- The platform is down.
- A Moonlight session is in progress.

Each of these is a *deferral*. It is logged once, when it begins, and the
next tick retries. A rolled-back binary is held until desk publishes another
one. A guest whose agent this host never installed waits for one
`agent_sync.py --adopt`. `--dry-run` says what would happen. `--reject` holds
the published binary and restores `agent.exe.previous` when the operator
finds a fault the probe cannot see, such as capture, audio, microphone or
gamepad. State is kept in `/var/lib/nivuus/guest-agent-sync.json`.

One pass runs at a time on the host: each holds a lock on
`/run/nivuus/agent-sync.lock` from start to end, `--dry-run`, `--adopt`,
`--retry` and `--reject` included. A pass that finds another one running
changes nothing and logs `deferred: another agent-sync run is in progress on
this host`. It exits 0, since the timer comes back, except with `--reject`,
which exits 1 so the operator runs it again. Before this lock (2026-11-30) a
hand-run pass that overlapped the unit was deferred by the guest, then
unstaged the binary the unit's pass was still delivering, and that pass
ended `refused`.

Tests:

- `tests/test_console_agent_sync.py` covers the host side, and
  `tests/test_console_agent_sync_lock.py` two passes that overlap.
- `tests/test_console_smartmontools_sync_lock.py` does the same for
  `guest/smartmontools_sync.py`, whose own lock is
  `/run/nivuus/smartmontools-sync.lock` (`guest/host_lock.py`).
- `make -C console test-guest-ps` runs the real script under pwsh against
  `tests/fake_guest_agent.ps1`.

### The virtio-fs shares after a wake from hibernation

A wake from S4 runs a new QEMU and new `virtiofsd` processes, while Windows
resumes the previous `virtiofs.exe` services, still `Running` on a FUSE
session that no longer exists: `E:` to `H:` stay listed but nothing opens
through them, silently. The host brings them back: `guest/share_heal.py`, run by `nivuus-guest-share-heal.timer`
(every 30 s), contacts the guest once per boot of it (each resume is a new
libvirt domain id) and every 5 minutes after, reads one directory entry
through every share the domain declares (`guest/share-heal.ps1`, sent inline
over WinRM because the share itself may be dead), and restarts only the
`NivuusShare_*` services whose letter does not answer. Each outcome is one
`share-heal:` journal line; a share still dead after its restart keeps the
unit failed until a later look (5 minutes on) finds it answering. `--dry-run` says what it would restart.
State is kept in `/var/lib/nivuus/guest-share-heal.json`. The reasoning, with
its sources, is the module's docstring.

Tests: `tests/test_console_share_heal.py` (decisions and seams) and
`tests/test_share_heal.ps1` (the guest script, in `make -C console
test-guest-ps`).

### What desk needs inside the guest

desk's agent needs Windows optional features the guest does not ship
enabled: its file bridge runs on ProjFS (`Client-ProjFS`). desk declares them
in `guest-requirements.json` at its package root, which the engine copies to
`/opt/nivuus-packages/desk/`; `guest/guest_requirements.py`, run by
`nivuus-guest-requirements.timer` (every 5 minutes), applies them. desk used
to enable ProjFS from its own activate hook and failed `nivuus update desk`
whenever the guest was off or hibernated; the guest is this package's, so the
work happens here, when the guest is up.

A pass contacts the guest once per boot of it (libvirt domain id), only once
provisioning is done (`PROVISION.done`), and enables with `-NoRestart` each
declared feature that is neither `Enabled` nor `EnablePending`. A feature that
needs a restart of the guest to take effect is logged once as a warning; the
guest is never restarted from here, and a wake from hibernation is not a
restart. A declaration this package does not understand is refused by name.
`--dry-run` reads the states and enables nothing. The file's format is a
contract with nivuus/desk: `tests/fixtures/guest-requirements-contract.json`,
the same file in both repositories, pinned by its sha256. State is kept in
`/var/lib/nivuus/guest-requirements.json`.

Tests: `tests/test_console_guest_requirements.py`.

## Limites connues

The host-side scripts were brought into the repository **verbatim** from the
production host, deliberately: a faithful copy first, parameterisation second
— rewriting them while moving them would have made any regression
indistinguishable from a transcription error. What that costs today, checked
file by file:

- **The GPU's PCI address is hard-coded.** `rebind-host-gpu.sh` carries
  `GPU_PCI=0000:01:00.0` while `resolve` already knows the real slot (it reads
  it from the hardware snapshot and derives `vfio-pci.ids` from it) and
  nothing substitutes it. On a machine whose GPU sits elsewhere, the rebind
  loop simply times out with a `WARNING` — the host silently never gets its
  card back.
- **The VM's address is repeated, not shared.** The chain pins the VM to
  `192.168.3.2` on `internalBridge` in four places: `MANAGED_VM_IP` in both
  `rules.sh`, `VM_IP` in `vm-idle-shutdown.sh`, `GUEST_IP` in
  `guest/winrm_exec.py` (which `winvm` calls). `handle-vm-start.sh` used to
  look it up itself, on the wrong bridge and through a `virsh domifaddr` that
  cannot answer here; since 2026-10-19 it no longer needs it and leaves the
  forward-ports to the `started/begin` hook.
- **Hooks reference `/opt/nivuus/…` paths that do not exist on a fresh
  target.** `bind-vfio-gpu.sh` and `rebind-host-gpu.sh` drive
  `docker compose -f /opt/nivuus/{ollama,media-manager}/docker-compose.yml`,
  the two CPU wrappers stop and restart the Tdarr CPU node from the same
  place, and `vm-idle-shutdown.sh` tries to bring ollama up on every idle
  cycle. All of these are guarded (`|| true`, or their failure is ignored),
  so they are noise rather than breakage.

Parameterising these constants from `resolve`'s output is the next phase's
work, not this one's.

## PCI passthrough only

The dedicated disk is handed over as a **whole PCI device**, never as a disk
image or a virtio block device. A machine whose NVMe cannot be detached from
the host is refused in `resolve` rather than silently downgraded — a console
that boots but performs like a laptop is worse than one that says why it
cannot be installed.

**The operator's `dedicated_nvme` answer chooses the device.** The host-root
exclusion is then an assertion on that choice, not the way the choice is
made. That direction is load-bearing: on the installer ISO — the package's
primary path — the host root is the live image, no PCI disk backs it, and a
selector deriving from it can only ever refuse. The engine adds the one
check the package cannot make: it refuses an answer naming the **install
target**, because a hook never sees the install config.

## Package structure

Beyond `hooks/` and `host/`, the package also carries:

| Directory | What it holds |
|---|---|
| `guest/` | The unattended LTSC build, the libvirt domain generator (`domain.py`), the retrogaming sync, and the provisioning scripts — moved here from `installer/windows-guest/` so the package is self-contained. `activate` now drives `fetch_payload.py`, `build.py` and `domain.py` through `guest_steps.py` (see above). Includes `guest/payload/agent/agent.exe`, the one offline payload binary vendored in the repository instead of fetched or built (see "`agent.exe` ships inside this package" above). |
| `tests/` | The package's own test suites — 26 files (23 Python plus the shell suites `test_handle_vm_start.sh`, `test_vm_control.sh` and `test_vm_idle_shutdown.sh`), all run by `console/Makefile`'s `test` target, which `installer/Makefile`'s `test-packages` delegates to. |

No file under `console/` **source** imports from `installer/common` or
anywhere else in `installer/` — the package is self-contained, which is what
makes a future `git filter-repo --path console` mechanical rather than a
rewrite. The boundary does not (yet) hold for the tests: `tests/test_console_resolve.py`
adds `installer/` to `sys.path` and imports `packages.manifest`/`packages.runner`/
`packages.wizard` to exercise `resolve` through the real engine contract —
a dated blocker for a future extraction, not a source-code exception.
