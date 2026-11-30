# Nivuus installer — build and test targets.
#
# build-iso     Build the bootable installer ISO (root; needs live-build).
# test-engine   Run the install engine against a loopback disk image (root).
# test-portal   Launch the web portal locally on :8080 for wizard testing.
# test-vm       Boot the built ISO in QEMU (UEFI) with the portal on :8080.
# test-netns    WAN wire proofs in network namespaces (root, tcpdump, dhclient).
# windows-unattend  Build the secondary ISO that unattends the Windows guest install.
# clean         Remove build artefacts.

INSTALLER_DIR := $(CURDIR)
ISO_DIR       := $(INSTALLER_DIR)/iso-build
ISO           := $(firstword $(wildcard $(ISO_DIR)/*.iso))
TARGET_IMG    ?= /tmp/nivuus-target.img
TARGET_SIZE   ?= 16G
OVMF          ?= /usr/share/OVMF/OVMF_CODE.fd

.PHONY: build-iso test-engine test-portal test-vm windows-unattend test-packages test-scripts test-netns clean help

help:
	@grep -E '^[a-zA-Z_-]+:.*' $(MAKEFILE_LIST) | sed 's/:.*//' | sort

build-iso:
	sudo $(ISO_DIR)/build.sh

# Standalone engine run against a fresh loopback image (fast iteration, no ISO).
# Usage: sudo make test-engine CONFIG=/path/to/config.json
test-engine:
	@test -n "$(CONFIG)" || { echo "Set CONFIG=/path/to/config.json"; exit 1; }
	@echo "Creating $(TARGET_SIZE) loopback image at $(TARGET_IMG)"
	truncate -s $(TARGET_SIZE) $(TARGET_IMG)
	$(eval LOOP := $(shell sudo losetup --find --show $(TARGET_IMG)))
	@echo "Loop device: $(LOOP)"
	NIVUUS_PROGRESS_DIR=/tmp/nivuus-progress \
	  sudo python3 $(INSTALLER_DIR)/install-engine/run.py \
	  --config $(CONFIG) --target /tmp/nivuus-mnt \
	  --nivuus-src $(dir $(INSTALLER_DIR)) ; \
	  sudo losetup -d $(LOOP)

test-portal:
	NIVUUS_PORTAL_HOST=0.0.0.0 NIVUUS_PORTAL_PORT=8080 \
	NIVUUS_PROGRESS_DIR=/tmp/nivuus-progress \
	  python3 $(INSTALLER_DIR)/webapp/main.py

# The wizard's i18n.js/regional.js driven under node (negotiation, fallback,
# regional proposals). Needs node >= 18; the catalog contract itself is
# checked by test_webapp_i18n.py in test-packages.
.PHONY: test-wizard-js
test-wizard-js:
	node $(dir $(INSTALLER_DIR))scripts/tests/test_webapp_i18n.mjs

test-vm:
	@test -n "$(ISO)" || { echo "No ISO found; run 'make build-iso' first"; exit 1; }
	@test -f $(TARGET_IMG) || truncate -s $(TARGET_SIZE) $(TARGET_IMG)
	qemu-system-x86_64 -enable-kvm -m 8192 -smp 8 \
	  -drive if=pflash,format=raw,readonly=on,file=$(OVMF) \
	  -drive file=$(ISO),media=cdrom \
	  -drive file=$(TARGET_IMG),format=raw,if=virtio \
	  -netdev user,id=n0,hostfwd=tcp::8080-:80 \
	  -device virtio-net,netdev=n0

# Run the package-engine test suite (no root, no chroot, no ISO).
#
# PYTHON is overridable because two of the 14 Python suites in the loop below
# need a dependency that is NOT in the Debian base: test_webapp_models needs
# pydantic v2 (bookworm ships v1) and test_install_engine_features needs
# jinja2 (the 3 shell suites of test-scripts need neither). Measured
# suite by suite, 2026-08-28. test_install_engine_base imports chroot_base,
# which imports `crypt`: removed in Python 3.13, so it needs <= 3.12 (the ISO
# is bookworm, 3.11). `make test-packages PYTHON=/path/to/venv/bin/python3`.
# The CI runs no Python tests at all (ci.yml sets test-paths: ""), so this target
# is the only aggregator there is - and an aggregator that fails for a missing
# dependency reads as "the engine is broken", which is the wrong thing to learn.
#
# 40 suites (2026-09-28): 14 run directly below (the engine/webapp/
# packages suites that stay outside console/), 3 shell suites are delegated to
# the `test-scripts` prerequisite below, and 23 are delegated to
# `console/Makefile`'s own `test` target - every suite testing code that lives
# under console/ moved to console/tests/ so that a later `git filter-repo
# --path console` is mechanical (everything the package owns is already under
# it). That includes the shell suite test_handle_vm_start.sh, wired up on the
# console side (this loop only ever ran .py files). PYTHON is propagated to the
# sub-make because 9 console suites import jinja2 - not pydantic, which nothing
# under console/ uses. console/guest/domain.py is exercised for real by
# test_windows_guest_production_domain.py, which calls main() end-to-end rather
# than stubbing it out - see docs/claude/console-activate-lessons.md, "domain.py is
# REPAIRED", for how that suite closed the gap.
# console's suites are HARDWARE-BOUND and cannot run on a CI runner: measured
# 2026-09-08, test_console_resolve fails 10 assertions there because the
# machine has no discrete GPU and no dedicated NVMe, so resolve refuses for a
# different reason than the test expects ("impossible de lire les identifiants
# PCI du GPU 01:00.0"). They had never run anywhere but this workstation until
# the CI job was added, which is how the dependency surfaced. Set
# CONSOLE_SUITES=0 to skip them; making them hermetic is follow-up work.
CONSOLE_SUITES ?= 1
PYTHON ?= python3

test-packages: test-scripts
	@for t in test_packages_manifest test_packages_capabilities \
	          test_packages_discovery test_packages_conflicts \
	          test_packages_dependencies \
	          test_packages_wizard test_packages_runner \
	          test_packages_state test_packages_releases \
	          test_packages_updater test_packages_updater_rollback test_packages_archive \
	          test_nivuus_cli test_packages_answers test_packages_fact_record test_self_update \
	          test_packages_units \
	          test_install_engine_packages_apply test_install_engine_packages_facts \
	          test_install_engine_packages_failures test_docker_repo test_docker_daemon_config \
	          test_common_regional test_webapp_i18n test_requirements_pins \
	          test_idempotence_harness \
	          test_install_engine_bootloader test_install_engine_packages \
	          test_packages_plan_order test_install_engine_stop_points \
	          test_webapp_models \
	          test_common_hardware \
	          test_install_engine_features \
	          test_webapp_runner \
	          test_install_engine_base test_orange_dhcp_options test_wan_orange_lan6 test_nivuus_bios test_hw_blackbox_ups \
	          test_firewalld_zone test_nivuus_wifi_post; do \
	    echo "--- $$t"; \
	    $(PYTHON) $(dir $(INSTALLER_DIR))scripts/tests/$$t.py || exit 1; \
	done
	@if [ "$(CONSOLE_SUITES)" = "1" ]; then \
	    $(MAKE) -C $(dir $(INSTALLER_DIR))console test PYTHON=$(PYTHON); \
	else \
	    echo "--- console suites skipped (CONSOLE_SUITES=0): hardware-bound"; \
	fi
	@echo "--- network-namespace suites not run here: make test-netns (root, tcpdump, dhclient)"

# Run the host-maintenance script suites (no root, no hardware, no Python).
#
# hw-blackbox.py, net-rps-ecores.sh and pcie-wifi-link-guard.sh are not the
# package engine, so they do not belong in the test-packages loop - but until
# 2026-08-29 they were in NO make target at all, named only in CLAUDE.md as
# commands to type by hand. That is the blind spot the dependency guards were
# in: a suite no target runs is a suite the CI cannot run either, and this
# repo's CI runs no Python tests at all (ci.yml sets test-paths: "").
#
# They guard hardware-facing scripts but need no hardware: all three build a
# fake tree under mktemp. Measured 2026-08-29 on a machine with none of the
# devices they describe - 27 + 20 + 16 assertions, exit 0 each.
#
# test_hw_blackbox comptait 26 assertions et ECHOUAIT UNE FOIS SUR HUIT jusqu au
# 2026-09-05 : son bloc de balancement faisait tourner le stimulus sur une
# horloge (un fil demon toutes les 10 ms) pendant que l echantillonneur lisait
# sur la sienne (20 ms), donc un battement qui pouvait faire sauter le pic du
# cycle pendant l apprentissage. Une suite qui echoue une fois sur huit cesse
# d etre lue, et celle-ci garde cette cible.
#
# They are a PREREQUISITE of test-packages rather than a trailing call, so that
# a base without pydantic - which stops the Python loop at test_webapp_models -
# cannot mask them. They need nothing, so they run first and always.
# Shell, so their own loop, as console/Makefile does for test_handle_vm_start.
# test_ha_cli_commands needs jq (present on the CI runner) and fails, rather
# than skipping, where it is missing: half of its transcript is the jq branch.
test-scripts:
	@for t in test_hw_blackbox test_net_rps_ecores test_pcie_wifi_link_guard test_orange_dhclient_hooks test_wan_cutover test_wan_orange_check test_ha_cli_token test_ha_cli_commands test_disk_maintenance test_optimize_cpu_thermal; do \
	    echo "--- $$t"; \
	    bash $(dir $(INSTALLER_DIR))scripts/tests/$$t.sh || exit 1; \
	done

# Run the suites that prove what really leaves the WAN interface (root,
# tcpdump and dhclient; they create network namespaces and write a scratch
# configuration under /etc/dhcp, so they are not part of test-packages and
# must not be run on a production router).
#
# A suite missing a prerequisite exits 77 ("skipped"), never 0: until
# 2026-11-14 both printed SKIP and exited 0, and no target ran them, so a
# skipped proof read exactly like a passed one. Skips are reported, and they
# fail the target under CI (CI=1 or CI=true), where a skip means the job is
# not provisioned to run the proof it claims to run.
NETNS_SUITES := test_wan_orange_cos test_orange_dhclient_wire

test-netns:
	@skipped=0; \
	for t in $(NETNS_SUITES); do \
	    echo "--- $$t"; \
	    bash $(dir $(INSTALLER_DIR))scripts/tests/$$t.sh; rc=$$?; \
	    if [ $$rc -eq 77 ]; then \
	        echo "--- $$t SKIPPED (missing prerequisite)"; skipped=$$((skipped + 1)); \
	    elif [ $$rc -ne 0 ]; then \
	        exit 1; \
	    fi; \
	done; \
	if [ $$skipped -gt 0 ]; then \
	    echo "--- $$skipped network-namespace suite(s) skipped"; \
	    case "$(CI)" in 1|true) echo "--- a skip is a failure under CI"; exit 1 ;; esac; \
	fi

# Build the secondary ISO that unattends the Windows guest install (root:
# inspecting the LTSC medium needs a loop mount).
# Usage: sudo make windows-unattend WINDOWS_ISO=/path/ltsc.iso DRIVERS_DIR=/path/payload
windows-unattend:
	@test -n "$(WINDOWS_ISO)" || { echo "Set WINDOWS_ISO=/path/to/ltsc.iso"; exit 1; }
	@test -n "$(DRIVERS_DIR)" || { echo "Set DRIVERS_DIR=/path/to/payload"; exit 1; }
	python3 $(dir $(INSTALLER_DIR))console/guest/build.py \
	  --windows-iso "$(WINDOWS_ISO)" --drivers-dir "$(DRIVERS_DIR)" \
	  $(if $(OUTPUT),--output "$(OUTPUT)",)

clean:
	-cd $(ISO_DIR) && sudo lb clean --purge
	-rm -rf $(ISO_DIR)/config/includes.chroot/opt/nivuus-installer
	-rm -rf $(ISO_DIR)/config/includes.chroot/opt/nivuus-src
	-rm -f $(TARGET_IMG)
