"""Which package files enter the guest image's fingerprint, and which do not.

Data only, split out of guest_steps.py so that classifying a module is a
one-line change in one small file. guest_fingerprint.package_inputs() hashes
BUILD_INPUT_FILES and BUILD_INPUT_DIRS; guest_fingerprint.undeclared_guest_modules()
refuses any .py directly under guest/ found in neither BUILD_INPUT_FILES nor
BUILD_INPUT_EXCLUDED. guest_steps.py re-exports all three.
"""

# The package's own files that shape the image: the build script and every
# module it renders from, the templates, and everything staged into the ISO
# from inside the package. About 200 KiB in total - reading them is the same
# trade-off already made for windows_medium.media_identity, on the cheap side of it: a few
# code files are affordable to hash, several gigabytes of medium are not.
# fetch_payload.py is in this list, and the reason is worth stating because
# the obvious one is WRONG: it is not "covered by payload_tree() anyway".
# guest_payload_step.payload_done() replays the fetch when a PINNED name is
# missing or build.py's list is incomplete, but a change to an unpinned
# download (Steam, virtio-win, WinFsp) leaves the tree as it is, and that
# change would reach the fingerprint through nothing at all. Hashing the
# file itself is the only signal that the downloader changed.
# The three modules fetch_payload.py was split into (2026-11-30) are listed
# for the same reason: they hold the pins and the extraction rules it used
# to carry, so leaving them out would let a winget bump reach the image
# with no fingerprint change at all.
BUILD_INPUT_FILES = ("build.py", "unattend_iso.py", "autounattend.py",
                     "apollo.py", "media.py", "payload.py",
                     "fetch_payload.py", "pinned_installers.py",
                     "payload_fetch.py",
                     "virtio_payload.py",
                     "winget_payload.py",
                     )
BUILD_INPUT_DIRS = ("templates", "provision", "probe", "assets")

# The modules under guest/ that deliberately do NOT enter the fingerprint,
# each with the reason it does not shape the image. This list is not
# decoration: undeclared_guest_modules() refuses any .py under guest/ that
# appears in neither it nor BUILD_INPUT_FILES, because a new module slipping
# into the image unfingerprinted would let a package upgrade reuse a stale
# ISO - silently, which is the whole failure class this mechanism exists to
# prevent. Adding a module here is a DECISION; make it explicitly.
BUILD_INPUT_EXCLUDED = {
    # Host-side timer, after provisioning: publishes the guest's Steam games
    # as Apollo entries (its two .ps1 travel inline over WinRM).
    "apollo_library.py": "runs on the host after provisioning, not in the image",
    "apollo_library_guest.py": "runs on the host after provisioning, not in the image",
    "apollo_library_meta.py": "runs on the host after provisioning, not in the image",
    "apollo_library_sync.py": "runs on the host after provisioning, not in the image",
    "apollo_library_plan.py": "runs on the host after provisioning, not in the image",
    "apollo_library_badges.py": "runs on the host after provisioning, not in the image",
    # Builds the libvirt domain, not the image. Listing it would force a
    # twenty-minute ISO rebuild every time the XML changes, which is the
    # opposite of what the fingerprint is for.
    "domain.py": "shapes the domain, not the image",
    # Same, for the throwaway HDR bench domain: never part of the console.
    "testdomain.py": "throwaway bench domain, never shipped",
    # Seeds the install domain's varstore with its one-shot boot entry.
    "boot_once.py": "shapes the domain's varstore, not the image",
    # Enrolls Microsoft's current Secure Boot keys into that varstore; its
    # pinned objects live in guest/secureboot/, outside BUILD_INPUT_DIRS.
    "secureboot_keys.py": "shapes the domain's varstore, not the image",
    # Host-side, post-install and optional: replays `retro install` against a
    # guest that already exists. Nothing of it is staged into the ISO.
    "retro_sync.py": "runs on the host after the install, not in the image",
    "retro_sync_paths.py": "runs on the host after the install, not in the image",
    "retro_sync_guest.py": "runs on the host after the install, not in the image",
    "retro_sync_witness.py": "runs on the host after the install, not in the image",
    "retro_sync_identity.py": "runs on the host after the install, not in the image",
    "retro_sync_steam.py": "runs on the host after the install, not in the image",
    # Operator tool for running one command in a live guest over WinRM.
    "winrm_exec.py": "operator tool, not staged into the image",
    # Host-side, after provisioning: delivers later desk agent releases to a
    # guest that already exists (with update-agent.ps1, staged on the
    # Console share at run time, never into the image).
    "agent_sync.py": "runs on the host after provisioning, not in the image",
    "agent_sync_guest.py": "runs on the host after provisioning, not in the image",
    "agent_bundle.py": "runs on the host after provisioning, not in the image",
    "host_lock.py": "runs on the host after provisioning, not in the image",
    # Host-side: restarts the guest's share services after a wake
    # (share-heal.ps1 travels inline over WinRM, never into the image).
    "share_heal.py": "runs on the host after provisioning, not in the image",
    "share_heal_guest.py": "runs on the host after provisioning, not in the image",
    # Host-side: installs the pinned smartmontools in an already provisioned
    # guest. The script it stages IS in the image (provision/assets/), and
    # is fingerprinted there; this driver is not.
    "smartmontools_sync.py": "runs on the host after provisioning, not in the image",
    # Host-side: parses what guest-ready-watch.py reads from the guest's
    # state directory over WinRM.
    "provision_state.py": "read by the host's readiness watch, not in the image",
    # Host-side: applies desk's declared guest requirements over WinRM.
    "guest_requirements.py": "runs on the host after provisioning, not in the image",
}
