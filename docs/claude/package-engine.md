# Package engine (nivuus.dev/v1)

**Package engine (2026-08-27)**: `installer/packages/` implements the
`nivuus.dev/v1` contract — a declarative `nivuus-package.yaml` plus three hooks
(`resolve`/`install`/`activate`). Packages are sibling repositories embedded
into the ISO via `PACKAGE_REPOS=… make build-iso` and discovered at
`/opt/nivuus-packages/*/` (override with `NIVUUS_PACKAGES_DIR`).

Three properties carry the design and are easy to break by accident:
* **`resolve` is read-only and runs before `partition`.** That is the only
  reason `bootloader` can stay where it is in `run.py`: the kernel cmdline is
  known before the disk is touched. Moving a package's cmdline contribution
  later would force the whole pipeline to be reordered.
* **`iommu` is read from the ACPI tables (`DMAR`/`IVRS`), never from
  `/sys/kernel/iommu_groups`.** The live ISO boots *without* `intel_iommu=on` —
  adding it is exactly what a passthrough package asks for — so a check on the
  active state would answer "no" on every capable machine and no such package
  would ever be offered.
* **The engine detects capabilities, the package detects details.** The engine
  must answer `requires.capabilities` before running any hook, so it cannot
  delegate. It stays coarse (`iommu`, `gpu-discrete`, `nvme-dedicated`,
  `cpu-hybrid`); the precise work — PCI functions, IOMMU groups, `vfio-pci.ids`
  — belongs to `resolve`.
* **A fourth event carries what `resolve` measured across the reboot
  (`installer/packages/facts.py`, 2026-08-28).** `{"event":"facts","facts":{…}}`
  — `resolve` **returns** facts, the engine persists them into
  `etc/nivuus/packages.json` (same 0600 file as the answers, mode unchanged),
  and `activate_cli.py` merges them into the `hw` it hands the activate hook.
  It exists because a `platform` package routinely measures something the
  install itself destroys — the console's dedicated NVMe is bound to
  `vfio-pci` by the very cmdline this installer writes, so at first boot
  `/sys/block` no longer lists it. **Precedence is settled and enforced in
  code: the fresh snapshot wins, a fact only fills a key detection did not
  produce** — a fact describes the world *before* the reboot, so it may never
  mask a measurement that can still be taken; a package wanting the
  pre-reboot value of something still observable must name its fact
  distinctly (`dedicated_nvme_size_bytes`, not `size_bytes`). A dropped fact
  is warned about, never silent. Facts are **not** gated on tier: unlike
  `kernel-cmdline`/`modules`/`hugepages-mib` they reach no boot chain, only
  the activate phase of the package that produced them. The channel has three
  links (runner → state file → activate_cli) and each has its own named
  assertion in the suites: cutting one names it.

Two more findings from implementing the engine, both worth knowing before
touching it:
* **`resolve` being read-only is a CONVENTION, not a sandbox.** Tested
  directly: a `resolve` hook that writes to disk succeeds, and the write
  persists — nothing chroots or restricts the subprocess. What the pipeline
  ordering actually depends on is that the engine never *asks* `resolve` to
  write and never *uses* anything it wrote, not that `resolve` is incapable. A
  malicious package owns the machine from the `install` phase onward
  regardless, since that runs as root. The rule protects against accident and
  ordering mistakes — real, worth having — but must be described as that, not
  as a security boundary. Real sandboxing would be its own project.
* **`crypt` is gone from the engine (fixed 2026-11-16).** It was removed from
  the stdlib in Python 3.13 (PEP 594) and made `run.py` unimportable there.
  `chroot_base._user` now hands a clear password to `chpasswd` on stdin
  inside the target, which hashes it through PAM with the target's own method
  (yescrypt on Debian); a pre-computed `password_hash` still goes through
  `chpasswd --encrypted`. Neither is ever on argv. CR, LF and NUL are refused
  (model and engine): chpasswd reads one `user:password` per line.

Activation uses a stamp (`/var/lib/nivuus/packages/<name>.activated`), not a
self-disabling unit: an interrupted activation must retry at the next boot
rather than believe it succeeded.

**Local updater (2026-09-28, plan `2026-09-28-updater-local`).** `nivuus
list|check|update [name…]|status|adopt <dir>` (`installer/packages/nivuus_cli.py`,
symlinked to `/usr/local/sbin/nivuus` by `steps/package_updates.py`, which
also enables the check-only `nivuus-check.timer`). A package is followed only
if its manifest declares `source: {github: owner/repo[, path: sub]}`; the tag
`vX.Y.Z` is the version, the archive is verified against `SHA256SUMS` **and**
the API asset `digest` (fail closed), extracted by `packages/archive.py` (member-by-member `realpath` checks —
**not** `tarfile`'s `filter=`, which bookworm's Python 3.11.2 rejects with
`TypeError`; the suites run on 3.13 and never saw it, a PR review did),
its manifest must carry the same name and version, recorded answers must
satisfy the new questions, `requires.packages` must be installed and not
`failed` — all before the directory is swapped. Then `install` (root `/`) +
`activate` replay, and the state gets `state`/`target_version`/`error`/
`updated_at`. A failed lay is rolled back and never retried by a bare
`nivuus update`, only by naming it (see the rollback paragraph below). `adopt` records a hand-laid package (tracked files only, no hook,
no invented answers); `nivuus answers <name> key=value…` then records them,
typed and validated by the package's own wizard rules, required secrets
asked on the terminal (never on argv); `secret=` with no value asks a recorded one again, the only way to correct it. An adopted package never ran `resolve`, so it also lacks the facts `activate` may need (the console's NVMe size and PCI address are unreadable once vfio-pci owns the disk); `nivuus facts <name> key=<json>…` (`packages/fact_record.py`) records them, each value decoded as JSON and the whole set validated by the engine's own `parse_facts_event`, under `state[name]["facts"]` — the key the updater and `activate_cli` already read, so a hand-recorded fact and a resolved one are the same thing to `activate`. `nivuus update --self` lays the
release's `installer/` subtree over the directory the CLI runs from (swap
with restore, refuses a git checkout, never combined with packages), records
the version in `STAMP_DIR/installer.json` — **not** in the package state,
which every command iterates as packages — then refreshes, from the same
verified archive, the installer's own units (`nivuus-check.*`,
`nivuus-package-activate@`) **that the machine already has**
(`packages/units.py`: content compared, atomic 0644, then `Reload` and a
restart of a changed enabled timer over D-Bus via `busctl`, never
`systemctl`, which a PID-namespaced session cannot use). It does so even when
the code is already current, so a machine laid by an older updater catches up. `console` declares `source: {github: nivuus/installer, path: console}`
(2026-10-03): the updater follows it through installer's releases, whose
archive carries `console/` stamped with installer's version. **Deferred**: HA
`update` entities via mqtt, the `shell` rename.

**A failed lay is rolled back (2026-11-16, `packages/lay.py`).** Until then
the previous copy was deleted right after the swap, before any hook ran: a
failing hook left the new tree in place, the package `failed` and out of bare
updates, and `nivuus update <name>` picked the same release again. Now the
previous copy waits under `.nivuus-packages-previous/` (sibling of the
packages directory, **not** under staging, which every run wipes) until
`install` and `activate` have both succeeded. On a hook failure it is put
back, **its own `install` and `activate` are replayed**, and the state says
`installed` at that version with `rolled_back_from` + `error`; a bare update
skips that one release and lays the next one, naming the package retries it.
`failed` now means only "nobody can vouch for this machine": an interrupted
lay (not rolled back — the kept copy is used by the next named update), or a
rollback whose own hooks failed. **What a rollback cannot undo is everything
the contract has no hook for**: files only the new version writes, data
migrated in place, images pulled, anything remote. `scripts/idempotence_harness.py
--package <previous> --rollback-from <newer>` measures the part that does come
back (and lists the files left behind); idempotence does not imply it — a hook
that writes a file only when missing replays cleanly and restores nothing.
Its scratch root is never empty: it starts with the etc/group and etc/passwd
a trixie debootstrap leaves (`scripts/target_base.py`, measured, sources
cited), because a hook may resolve a group from the target instead of
guessing a GID (media-manager does, for `render`, whose GID is dynamic).
It also carries the accounts the `apt:` packages of every manifest involved
create (`APT_ACCOUNTS`, measured per package), since the engine installs
those before any hook: desk refuses to write coturn's configuration without
coturn's `turnserver` group, and its release gate failed on 2026-12-01 until
the harness seeded it. Unprivileged, those groups take the harness's own GID,
so a hook that gives a file such a group (as root does on a target) can.

**An update checks what the release requires, within what the machine can
know (`packages/requirements.py`).** Only what the release **adds** over the
installed manifest is checked, because the rest cannot be measured again: the
console's NVMe leaves `/sys/block` once vfio-pci owns it, and **the selected
install features are recorded nowhere on the target**. An added capability is
measured (`detect_capabilities`); an added feature is refused by name, since
it cannot be verified — a release adding one is blocked until the engine
records features. **`apt:` is installed, as at install time** (since
2026-12-01): every name the release DECLARES that no installed package
satisfies — by name or by `Provides`, so console's virtual `qemu-kvm` counts —
is installed (`apt-get update`, then one `apt-get install` per package) before
the first directory is swapped, and an apt failure refuses the batch with
nothing laid. Every declared name is checked, not only what the release adds:
`desk` was adopted by hand, never went through the engine, and its `coturn`
(declared since its first manifest) stayed absent through every update while
its install hook kept writing `/etc/turnserver.conf` for it — the "warn only
about what is added" rule never saw it, and desk's TURN relay was dead.
(History: `home-manager` has declared `apt: []` since its PR #11 of 2026-11-30,
and its manifest test refuses any Docker package name; Docker comes from the
`docker` feature below.)
A packages directory that is missing or unreadable while packages are
recorded is now an `UpdateError` (`discover(strict=True)`), not a list of
packages "not followed" with exit 0. `units.refresh` notes each unit in
`STAMP_DIR/units-reload.pending` before replacing it and drops the note only
after `Reload`, so a reload that failed is replayed by the next run.

**Arming `activate` takes three copies onto the target, and the whole phase is
dead if any is missed** (it was, on the first cut of this branch, while the
install still reported success — `systemctl enable` ran with `check=False`).
`apply_packages()` does all three: it copies
`configs/systemd/nivuus-package-activate@.service` out of the payload into
`{target}/etc/systemd/system/`, chmods `activate_cli.py` executable **in
place** at `/opt/nivuus/installer/packages/` — the unit's `ExecStart` points
there, *not* at `/usr/local/sbin`, because the script computes its own
`sys.path` from `__file__` and a copy elsewhere cannot import `common`/`packages` —
and copies each **selected** package's directory to
`{target}/opt/nivuus-packages/<name>/` (the live medium's copy is on the LIVE
root and does not survive the reboot). Enablement is a **direct symlink** into
`multi-user.target.wants/`, which is precisely what `systemctl enable` does for
a `WantedBy=multi-user.target` template unit — chosen over shelling into the
chroot because `systemctl` fails silently in constrained environments (see the
PID-namespace note in [host-shell-gotchas.md](host-shell-gotchas.md)) and a symlink either exists or raises.

**A fourth broken link, found by re-review after the first three were fixed:
`python3` itself was never guaranteed on the target.** `debootstrap.py`'s
`BASE_INCLUDE` has no `python3`, and the only other installer of it
(`install.sh`'s `python3-pip`) runs only behind the optional `kvm-vfio`/
`thermal` features — so a minimal install that selects a package but neither
feature reached first boot with no interpreter for the unit's own
`ExecStart`, silently, forever (the apt call was `check=False`, and the
stamp file is only written on success, so it retried every boot with no
error surfaced anywhere). Fixed by splitting the one apt call into two:
`ACTIVATE_APT = ["python3", "python3-yaml"]` (the activate phase's own hard
requirements — `activate_cli.py` needs an interpreter to run at all and
re-parses the manifest with PyYAML at first boot, and nothing else pulls
either in) is installed in its own `apt-get` call whose failure raises
`StepError` and stops the install. The packages' own declared `apt`
(`manifest.apt`) is installed **one `apt-get` call per package**
(`steps/apt.py`), and a failure is fatal too, raised before any install hook
runs: apt refuses a whole transaction over one unknown name, so the former
single lenient call let `home-manager`'s nonexistent `docker-compose-v2`
silently drop `console`'s qemu/libvirt and `desk`'s coturn (audit
2026-11-16). Every package is tried first, then the StepError names each
failing package with apt's last lines. Never merge these calls back.

**The `docker` feature installs Docker CE from Docker's repository (2026-11-16,
owner's decision; supersedes Debian's `docker.io`/`docker-compose`).**
`steps/docker_repo.py` lays `/etc/apt/keyrings/docker.asc` and a deb822
`/etc/apt/sources.list.d/docker.sources` (target's suite, `dpkg
--print-architecture` of the target, `stable`), runs `apt-get update`, then one
fatal apt call for `docker-ce docker-ce-cli containerd.io docker-buildx-plugin
docker-compose-plugin`; `docker compose version` is checked in the target,
`install_daemon_config` writes `daemon.json`, then `systemctl enable docker`.
The key is **shipped** (`templates/docker-archive-keyring.asc`, fingerprint
`9DC8 5822 9FC7 DD38 854A E2D8 8D81 803C 0EBF CD88`), never fetched at install
time; `test_docker_repo.py` fails if its fingerprint changes. Packages of the
suite declare no Docker apt name: they rely on this feature. The default Debian
suite of the engine and the portal is `trixie` (`common/debian.py`); bookworm
stays selectable and Docker's repository serves both.

**Kernel parameters are validated in `plan_packages`, not in `bootloader`.**
The allowlist lives in `bootloader.py::grub_defaults`, which runs at step 7 —
after `partition` has wiped the disk. `plan_packages` now calls it purely for
its validation, so `vfio-pci.ids=$(x)` is refused while the target is still
untouched. Same reason the package state file (`etc/nivuus/packages.json`) is
written **after each package**, not once at the end: a residue that describes
itself beats a partially applied install with no record.

**The wizard does not offer packages yet (2026-08-27, a named gap, not a footnote).**
`webapp/static/js/app.js` and `webapp/templates/wizard.html` call no
`/api/packages` route — packages exist in the engine and in `discover()`, but
nothing renders them for a human to pick. The only way to install one today is
a config carrying `packages: {"console": {...}}` directly (the engine path,
exercised by `test_install_engine_packages.py` and the end-to-end proof in the
console-package-hote plan's Task 7), never through the portal. Wiring the
wizard is deliberately deferred, not forgotten.

Tests: `cd installer && make test-packages` (needs a Python with `pydantic`
and `jinja2` — not the Debian base — via `PYTHON=/path/to/venv/bin/python`).
**39 suites, measured 2026-08-29 (after the `requires.packages` guards, the
three host-script suites and `test_windows_guest_winrm_exec` were wired into
the aggregator): 38 exit 0, and
`test_webapp_models` could not be run on a python3.13-only base, where the
installed `pydantic` belongs to a python3.11 that no longer has a binary.**
13 run directly by `installer/Makefile` (the engine/webapp/packages suites that
stay outside `console/`), 3 shell suites delegated to its `test-scripts`
prerequisite (`test_hw_blackbox`, `test_net_rps_ecores`,
`test_pcie_wifi_link_guard` — they guard hardware-facing scripts but build fake
trees under `mktemp`, so they need no hardware and no Python; they are a
prerequisite rather than a trailing call so a base without `pydantic` cannot
mask them), and 23 delegated to `console/Makefile`'s own `test` target —
the 8 `test_console_*` suites (`test_console_guest_steps` and
`test_console_guest_ready` are phase 2d's own), `test_vm_wake_gate`,
`test_retro_marker_bridge`, the 12 `test_windows_guest_*` suites and the
shell suite `test_handle_vm_start.sh`, all of them living under
`console/tests/`. That last one was wired up on 2026-08-28 (it has its own
loop in `console/Makefile`, since the Python loop only runs `.py` files): it
is the only guard on the 2026-08-24 infinite-wake bug, and reintroducing
that bug was measured to leave every Python suite green. No file under
`console/` **source** imports from `installer/common` or anywhere else in
`installer/` — verified with `grep -rn 'from common\|import common' console/`,
which returns nothing. **That grep is too narrow to prove the whole
boundary, and does not**: `console/tests/test_console_resolve.py` puts
`installer/` on `sys.path` and imports `packages.manifest`/`packages.runner`/
`packages.wizard` to exercise `resolve` through the real engine contract —
a real, dated blocker for the day this package is extracted with
`git filter-repo`, not a source-code exception.
Spec: `docs/superpowers/specs/2026-08-27-decoupage-installer-console-design.md`,
phase 2d's own design: `docs/superpowers/specs/2026-08-28-console-activate-invite-design.md`.
