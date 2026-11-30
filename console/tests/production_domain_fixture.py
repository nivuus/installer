"""Shared harness of the production-domain suites
(test_windows_guest_production_domain*.py): the import path, the GPU and NVMe
records domain_xml() is fed, and the checks.

Importing it puts console/guest and console/ on sys.path, so `import domain`
and `import hardware` work after it."""
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "console" / "guest"))
sys.path.insert(0, str(REPO / "console"))

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


def check_raises(label, exc_type, fn):
    # exc_type may be a single exception class or a tuple of classes (`except
    # exc_type` accepts both) -- so the failure message must not assume
    # `.__name__` exists, which a tuple does not have.
    want = " or ".join(t.__name__ for t in exc_type) if isinstance(exc_type, tuple) \
        else exc_type.__name__
    try:
        fn()
    except exc_type:
        return
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{label}: raised {type(exc).__name__}, want {want}")
        return
    failures.append(f"{label}: did not raise {want}")


GPU = [
    {"address": "0000:01:00.0", "domain": "0x0000", "bus": "0x01",
     "slot": "0x00", "function": "0x0", "id": "10de:2786", "description": "GPU"},
    {"address": "0000:01:00.1", "domain": "0x0000", "bus": "0x01",
     "slot": "0x00", "function": "0x1", "id": "10de:22bc", "description": "audio"},
]
NVME = {"address": "0000:03:00.0", "domain": "0x0000", "bus": "0x03",
        "slot": "0x00", "function": "0x0", "id": "144d:a808", "description": "nvme"}

