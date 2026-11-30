"""The seven steps that build the console's Windows guest, and what lets them skip.

This module and the ones it is split into DECIDE: what to launch, in which
order, and what may be skipped. They launch nothing. Every step carries the argv it would run, an
`already_done()` predicate that is a pure observation of the filesystem and of
`virsh`, and a `run()` that performs it. That separation is what makes the
whole phase testable without building a gigabyte ISO and without starting the
production domain - starting it detaches the GPU from the host, which stops
ollama, nvidia-persistenced and the Tdarr nodes.

Two rules govern the predicates, and they are not symmetric:

  * WHEN IN DOUBT, REBUILD. Any read or parse error on the fingerprint file
    means "rebuild", never "skip". Rebuilding by mistake costs twenty minutes;
    skipping by mistake ships a console that does not match the answers given.
  * A REFUSAL NAMES ITS CAUSE. A disk too small, a medium that is not there,
    an empty secret: each raises GuestBuildError with a sentence an operator
    can read, never a raw traceback.

Nothing in them imports from installer/: the package must run on a Debian that
has never seen this installer. The few literals shared with console/guest/ are
copied, with a pointer to their source, rather than imported - guest/build.py,
guest/autounattend.py and guest/domain.py all import jinja2 at module scope,
and the activate phase only guarantees python3 and python3-yaml on the target.

WHERE EACH PART LIVES. This module plans: it validates the answers and wires
the seven steps, and it re-exports every name the hooks and the suites reach
through it. Each step family keeps its predicate next to its run(), with the
failure each one prevents:

  guest_step.py          Step, GuestBuildError, DOMAIN_NAME, default_runner/virsh
  guest_disk.py          the dedicated disk's size and the GAMES partition
  windows_medium.py      the 'windows_iso' answer, its on-target copy, its identity
  iso_volume.py          ISO 9660 volume size: is a copy of the medium complete
  guest_build_inputs.py  BUILD_INPUT_FILES / _DIRS / _EXCLUDED (data only)
  guest_fingerprint.py   fingerprint, stamp, payload and package-input digests
  guest_secret_step.py   `secrets`: the three 0600 secret files
  guest_payload_step.py  `payload`: is the offline payload staged for this build
  guest_build_step.py    `build`: ImageBuild, is the ISO current, build it
  qemu_access.py         qemu's owner and the grants that let it open the media
  guest_wipe_guard.py    disk modes and refuse_implicit_wipe()
  el_torito.py           where an ISO keeps its UEFI El Torito boot image
  boot_medium.py         `medium`: the no-prompt boot overlay of the medium copy
  guest_domain_step.py   `define` and `start`: DomainProbe (no keystroke, ever)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable, Mapping

HERE = Path(__file__).resolve().parent
GUEST_DIR = HERE / "guest"

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import qemu_build  # noqa: E402
# Re-exported: the identity helpers lived here first and the suites still
# reach them through this module.
from nvme_identity import (  # noqa: E402,F401
    FACT_KEY as NVME_IDENTITY_FACT, dedicated_nvme_identity,
    disk_pci_identity, domain_matches_disk, hostdev_source_addresses,
    recorded_identity)

# The split modules, re-exported: the hooks and the suites import these names
# from guest_steps, where they lived before the split.
from guest_build_inputs import (  # noqa: E402,F401
    BUILD_INPUT_DIRS, BUILD_INPUT_EXCLUDED, BUILD_INPUT_FILES)
from guest_build_step import ImageBuild  # noqa: E402
from guest_disk import (  # noqa: E402,F401
    GIB, MIN_GAMES_GIB, PARTITION_OVERHEAD_GIB, WINDOWS_MIN_GIB,
    data_partition_gib, disk_bytes)
from guest_domain_step import (  # noqa: E402,F401
    DOMAIN_UP_STATES, NVRAM_PATH, DomainProbe)
from boot_medium import (  # noqa: E402,F401
    BOOT_MEDIUM_FILENAME, boot_medium_current, boot_medium_path,
    build_boot_medium)
from guest_fingerprint import (  # noqa: E402,F401
    FINGERPRINT_VERSION, _secret_digest, build_fingerprint, build_is_current,
    build_stamp_path, package_inputs, payload_tree, undeclared_guest_modules,
    write_build_stamp)
from guest_payload_step import (  # noqa: E402,F401
    PAYLOAD_AGENT_DIR, agent_staged, payload_done, payload_witnesses,
    retro_wanted)
from guest_secret_step import (  # noqa: E402
    secret_answer, secrets_done, write_secrets)
from guest_step import (  # noqa: E402,F401
    DOMAIN_NAME, GuestBuildError, Step, command_label, default_runner,
    default_virsh)
from guest_wipe_guard import (  # noqa: E402,F401
    DISK_MODES, LIBVIRT_QEMU_CONFIG_DIR, domain_definition_on_disk,
    refuse_implicit_wipe, requested_disk_mode)
from iso_volume import (  # noqa: E402,F401
    ISO_BLOCK_SIZES, ISO_IDENTIFIER, ISO_MAX_DESCRIPTORS, ISO_PVD_TYPE,
    ISO_SECTOR, ISO_SYSTEM_AREA, ISO_TERMINATOR_TYPE, copy_is_complete,
    iso_volume_size)
from qemu_access import (  # noqa: E402,F401
    QEMU_STATE_DIR, grant_qemu_access, grant_qemu_ancestor_traverse,
    resolve_qemu_owner)
from windows_medium import (  # noqa: E402,F401
    WINDOWS_MEDIA_FILENAME, copy_windows_medium, media_identity,
    require_windows_iso_answer, windows_media_path)

# guest/build.py's own defaults for the two answers the wizard does not ask.
DEFAULT_APOLLO_USER = "nivuus"
DEFAULT_HOSTNAME = "NIVUUS-WIN"

# console/wizard.yaml's own default for the 'guest_workdir' answer (a plain
# string from a YAML file the packages engine reads, which no hook can
# import; console/hooks/activate.py keeps its own literal of it). install.py
# needs this SAME default to know where to place the copy this module then
# expects to find under it. The literal lives in console/guest_secrets.py,
# shared with every reader of the secrets the `secrets` step writes under
# it, and is re-exported from here.
from guest_secrets import DEFAULT_GUEST_WORKDIR, SECRET_FILES  # noqa: E402, F401


def _retro_flag(answers: Mapping[str, object]) -> list[str]:
    """--retro / --no-retro, but only when the wizard actually answered.

    Both scripts default the switch to None, and that None means "do what the
    wizard recorded on this host", never "off". Here we ARE that answer, so
    passing it explicitly is the honest form; omitting the flag when the key
    is absent leaves the marker in charge, exactly as designed.
    """
    if "retro" not in answers:
        return []
    value = answers["retro"]
    if not isinstance(value, bool):
        raise GuestBuildError(
            f"the answer 'retro' expects true or false, got {value!r}")
    return ["--retro" if value else "--no-retro"]


def plan_steps(answers: Mapping[str, object], hw: Mapping[str, object],
               workdir: str, *, virsh: Callable[..., object] | None = None,
               runner: Callable[..., None] | None = None,
               size_of: Callable[[str], int] | None = None,
               python: str | None = None,
               build_inputs: Mapping[str, str] | None = None,
               pci_address_of: Callable[[str], str | None] | None = None,
               qemu_owner: Callable[[], tuple[int, int]] | None = None,
               grant_ancestors: Callable[[Path, int], None] | None = None,
               chown: Callable[[str, int, int], None] | None = None,
               chmod: Callable[[str, int], None] | None = None,
               extract: Callable[[str, str], bytes] | None = None,
               varstore_exists: Callable[[], bool] | None = None,
               definition_on_disk: Callable[[], bool] | None = None,
               published_agent: Callable[[], object] | None = None,
               retro_marker: str | None = None
               ) -> list[Step]:
    """The seven steps, in order, for this host's answers. Runs nothing.

    `virsh`, `runner`, `size_of`, `pci_address_of`, `qemu_owner`, `chown`,
    `chmod`, `extract` and `varstore_exists` are injectable so tests can
    replace them: the real
    ones read -
    and, for `start`, drive - the production domain, walk the real
    /sys/block tree, read /var/lib/libvirt/qemu's owner, actually chown a
    file only root can hand off, or read a 5 GB medium with 7z - none of
    which a test suite can afford to do for
    real.
    """
    virsh = virsh or default_virsh
    runner = runner or default_runner
    qemu_owner = qemu_owner or resolve_qemu_owner
    chown = chown or os.chown
    chmod = chmod or os.chmod
    # Injectable like every other reader here, and for the same reason: the
    # real one reads /etc/libvirt/qemu, so a test suite that did not replace
    # it would conclude from whatever VMs happen to exist on the machine
    # running the tests.
    definition_on_disk = definition_on_disk or domain_definition_on_disk
    # The real one runs getfacl/setfacl on the workdir's ancestors; injected
    # by suites that observe the call rather than the host's ACLs.
    grant_ancestors = grant_ancestors or grant_qemu_ancestor_traverse
    python = python or sys.executable or "python3"

    secrets = {key: secret_answer(answers, key) for key in SECRET_FILES}
    retro_flag = _retro_flag(answers)
    # What the payload must carry, decided like fetch_payload.py and build.py
    # decide it (see retro_wanted). `retro_marker` is injectable for the
    # same reason as definition_on_disk: the real one is /etc/nivuus/retro.json
    # on whatever machine runs the suite.
    retro = retro_wanted(answers, retro_marker)
    disk_mode, disk_mode_explicit = requested_disk_mode(answers)
    # NEVER synthesised: --target-disk-verified is build.py's record that a
    # HUMAN checked which disk this is. Inventing it here would forge that
    # signature and disarm the one guard build.py does have.
    verified_flag = (["--target-disk-verified"]
                     if answers.get("target_disk_verified") is True else [])

    disk = str(answers.get("dedicated_nvme") or "").strip()
    if not disk:
        raise GuestBuildError(
            "the answer 'dedicated_nvme' is empty; there is no disk to give "
            "the console.")
    # Validated for its own sake only - a wizard/standalone-config answer
    # that was never given at all is a contract error worth naming here.
    # What actually gets USED from here on is windows_media_path(root)
    # below, never this raw value: see the comment on source_iso.
    require_windows_iso_answer(answers)

    data_gib = data_partition_gib(disk_bytes(disk, hw, size_of))

    root = Path(workdir)
    secret_dir = root / "secrets"
    payload_dir = root / "payload"
    iso_out = root / "nivuus-unattend.iso"
    secret_paths = {key: secret_dir / name for key, name in SECRET_FILES.items()}

    # NOT the raw 'windows_iso' answer validated above: that is the
    # wizard's LIVE-MEDIUM path, which console/hooks/install.py is the only
    # phase to ever see alongside the target it copies onto (see that
    # file's module docstring - by the time this function runs, at
    # activate, the live medium is long gone). Every step below - build,
    # define, the fingerprint - reads THIS copy instead.
    source_iso = str(windows_media_path(root))

    payload_cmd = [python, str(GUEST_DIR / "fetch_payload.py"),
                   "--drivers-dir", str(payload_dir)] + retro_flag
    build_cmd = [python, str(GUEST_DIR / "build.py"),
                 "--windows-iso", source_iso,
                 "--drivers-dir", str(payload_dir),
                 "--output", str(iso_out),
                 "--key-file", str(secret_paths["ltsc_key"]),
                 "--password-file", str(secret_paths["admin_password"]),
                 "--apollo-password-file", str(secret_paths["apollo_password"]),
                 "--apollo-user", str(answers.get("apollo_user",
                                                  DEFAULT_APOLLO_USER)),
                 "--hostname", str(answers.get("hostname", DEFAULT_HOSTNAME)),
                 "--data-partition-gb", str(data_gib),
                 "--disk-mode", disk_mode] + retro_flag + verified_flag
    # No --replace: redefining an existing domain makes the next boot of a
    # hibernated Windows resume into changed hardware and discard the session.
    #
    # BOTH media, and they are not interchangeable. The production template
    # otherwise boots the NVMe, which at this point is blank: Setup would
    # never start. The official medium is what boots; iso_out - the ISO the
    # build step just produced - is NOT bootable, it is the answer and payload
    # medium Setup reads once running. A later step redefines the domain
    # without either, once the guest is installed.
    #
    # The medium the domain boots is NOT source_iso itself but its no-prompt
    # overlay (boot_medium.py), which the `medium` step builds just before.
    boot_iso = str(boot_medium_path(root))
    define_cmd = [python, str(GUEST_DIR / "domain.py"), "define",
                  "--windows-iso", boot_iso,
                  "--unattend-iso", str(iso_out)]
    # The domain names qemu_build.EMULATOR, and libvirt checks that binary
    # exists AT DEFINE TIME - so the patched QEMU is built here, before
    # `define`, not lazily before `start`. Skipped whenever the prefix
    # already carries the version and patch this package ships (see
    # qemu_build.qemu_built): a re-activation never recompiles for nothing,
    # a vendored patch update always does.
    qemu_cmd = qemu_build.build_command()
    start_cmd = ["virsh", "start", DOMAIN_NAME]

    domain = DomainProbe(virsh, disk, hw, boot_iso, iso_out, pci_address_of,
                         **({"varstore_exists": varstore_exists}
                            if varstore_exists else {}))
    extract_kw = {"extract": extract} if extract else {}

    def medium_done() -> bool:
        # A provisioned console (media-less domain on the right disk) needs
        # no install medium at all: never rebuild the overlay for it, nor
        # fail its re-activation over a tool only an install needs.
        if domain.answer_iso_consumed():
            return True
        if not boot_medium_current(source_iso, Path(boot_iso), **extract_kw):
            return False
        grant_qemu_access([Path(boot_iso)], qemu_owner(), chown)
        return True

    def medium_run() -> None:
        build_boot_medium(source_iso, Path(boot_iso), runner=runner,
                          **extract_kw)
        grant_qemu_access([Path(boot_iso)], qemu_owner(), chown)

    def refuse_wipe() -> None:
        refuse_implicit_wipe(disk, disk_mode, disk_mode_explicit,
                             defined_xml=domain.defined_xml,
                             definition_on_disk=definition_on_disk,
                             pci_address_of=pci_address_of)

    image = ImageBuild(
        answers=answers, data_gib=data_gib, root=root, source_iso=source_iso,
        payload_dir=payload_dir, iso_out=iso_out, command=build_cmd,
        runner=runner, qemu_owner=qemu_owner, chown=chown, chmod=chmod,
        refuse_implicit_wipe=refuse_wipe,
        answer_iso_consumed=domain.answer_iso_consumed,
        build_inputs=build_inputs, grant_ancestors=grant_ancestors)

    return [
        Step("secrets", lambda: secrets_done(secret_paths, secrets),
             lambda: write_secrets(secret_dir, secret_paths, secrets), None, None,
             "write the three 0600 files build.py reads its secrets from"),
        Step("payload",
             lambda: payload_done(payload_dir, published_agent, retro),
             lambda: runner(payload_cmd), payload_cmd,
             None, "fetch the offline payload binaries"),
        Step("build", image.build_done, image.build_run, build_cmd, image.fingerprint,
             "build the unattended Windows ISO"),
        Step("qemu", qemu_build.qemu_built, lambda: runner(qemu_cmd), qemu_cmd,
             None, "build the anti-detection QEMU the domain runs on"),
        Step("medium", medium_done, medium_run, None, None,
             "build the no-prompt boot overlay of the Windows medium"),
        # `command` is the argv for a fresh host; define_argv() appends
        # --replace at run time when a stale domain is actually there.
        Step("define", domain.domain_defined,
             lambda: runner(domain.define_argv(define_cmd)), define_cmd,
             None, "define the libvirt domain from detected hardware"),
        Step("start", domain.domain_up,
             lambda: domain.start(runner, start_cmd), start_cmd, None,
             "start the guest so Windows Setup runs unattended"),
    ]
