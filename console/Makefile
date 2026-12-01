# Nivuus console package — test target.
#
# test          Run every suite under console/tests/ (Python and shell).
# test-guest-ps Run guest/update-agent.ps1, guest/share-heal.ps1,
#               provision/assets/agent-firewall.ps1 and
#               provision/assets/smartmontools.ps1 against a fake guest,
#               statically guard native stderr redirections, and check that
#               Invoke-Python keeps the retro report's text intact (needs pwsh).

CONSOLE_DIR := $(CURDIR)

.PHONY: test test-guest-ps help

help:
	@grep -E '^[a-zA-Z_-]+:.*' $(MAKEFILE_LIST) | sed 's/:.*//' | sort

# Run the console package's own test suite (no root, no chroot, no ISO).
#
# PYTHON is overridable because 9 of these suites import jinja2 (through
# guest/domain.py, guest/autounattend.py, guest/apollo.py and
# guest/testdomain.py), which is NOT in the Debian base: `make test
# PYTHON=/path/to/venv/bin/python3`. Measured suite by suite, 2026-08-28, by
# blocking the jinja2 import: test_retro_marker_bridge and the 8 non-media
# test_windows_guest_* suites fail without it. NOT pydantic - nothing under
# console/ imports it; the single pydantic-dependent suite (test_webapp_models)
# stayed in installer/Makefile with the portal.
#
# EVERY suite runs, and the target fails at the end naming each one that
# failed. The suites are found by name - console/tests/test_*.py and
# test_*.sh - never listed by hand: the hand-written list had drifted
# (test_console_idle_cap.py was in no target at all, so nothing ever ran it),
# and a suite no target runs is a suite that cannot fail. The helpers there
# (*_fixture.py, fake_guest_agent.ps1) do not match the pattern; the
# PowerShell suites have their own target below.
#
# The loop used to stop at the first failing suite. test_console_resolve is
# hardware-bound (the resolve hook reads the GPU's PCI IDs from the real
# /sys/bus/pci of the machine running it) and came second, so on any machine
# but the reference host the 40 suites after it never ran and nothing said so.
# A failure is now recorded and the loop goes on; the exit status is still
# non-zero on any failure, and the closing lines name every failed suite.
#
# test_*.sh are shell, not Python, hence a loop of their own. The old
# scripts/tests aggregator never ran test_handle_vm_start.sh: it is the only
# guard on the 2026-08-24 infinite-wake bug (an unreachable libvirtd read as a
# transitional state), and reintroducing that bug was measured to leave every
# Python suite green.
PYTHON ?= python3
PY_SUITES := $(sort $(wildcard $(CONSOLE_DIR)/tests/test_*.py))
SH_SUITES := $(sort $(wildcard $(CONSOLE_DIR)/tests/test_*.sh))

test:
	$(if $(PY_SUITES),,$(error no test_*.py under $(CONSOLE_DIR)/tests))
	@failed=""; \
	for f in $(PY_SUITES); do \
	    t=$$(basename $$f .py); echo "--- $$t"; \
	    $(PYTHON) $$f || failed="$$failed $$t"; \
	done; \
	for f in $(SH_SUITES); do \
	    t=$$(basename $$f .sh); echo "--- $$t"; \
	    bash $$f || failed="$$failed $$t"; \
	done; \
	total=$(words $(PY_SUITES) $(SH_SUITES)); \
	if [ -n "$$failed" ]; then \
	    echo "--- $$(echo $$failed | wc -w) of $$total console suites FAILED:" >&2; \
	    for t in $$failed; do echo "    $$t" >&2; done; \
	    exit 1; \
	fi; \
	echo "--- all $$total console suites passed"

# guest/update-agent.ps1 is the one guest-side transaction that replaces the
# desk agent of a provisioned guest; test_update_agent.ps1 runs the REAL
# script under pwsh with the Windows-only commands (Task Scheduler, process
# and TCP tables) replaced by fake_guest_agent.ps1. It needs PowerShell, which
# the Python test image lacks, hence a target of its own; it FAILS when pwsh is
# absent rather than skipping, so a green run always means the script ran.
# In a container: docker run --rm -v "$PWD":/w -w /w \
#   mcr.microsoft.com/powershell:7.4-debian-12 make -C console test-guest-ps
# (or call pwsh -File console/tests/test_update_agent.ps1 directly when make
# is not in the image). Runs PowerShell 7; the guest runs Windows PowerShell
# 5.1, so the script keeps to 5.1 syntax - that is reviewed, not tested here.
PWSH ?= pwsh

test-guest-ps:
	@command -v $(PWSH) >/dev/null || { echo "test-guest-ps: $(PWSH) not found" >&2; exit 1; }
	$(PWSH) -NoProfile -File $(CONSOLE_DIR)/tests/test_update_agent.ps1
	$(PWSH) -NoProfile -File $(CONSOLE_DIR)/tests/test_share_heal.ps1
	$(PWSH) -NoProfile -File $(CONSOLE_DIR)/tests/test_smartmontools.ps1
	$(PWSH) -NoProfile -File $(CONSOLE_DIR)/tests/test_agent_firewall.ps1
	$(PWSH) -NoProfile -File $(CONSOLE_DIR)/tests/test_native_stderr.ps1
	$(PWSH) -NoProfile -File $(CONSOLE_DIR)/tests/test_python_encoding.ps1
