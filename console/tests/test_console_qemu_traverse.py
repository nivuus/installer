#!/usr/bin/env python3
"""qemu must be able to WALK to the workdir, whoever created its ancestors.

Measured on the reference host on 2026-11-30: qemu could not open
/var/lib/nivuus/guest/windows-source.iso. The workdir itself carried the
`o+x` grant_qemu_traverse() gives it, but its parent /var/lib/nivuus was
0750 root:root - created first by another Nivuus component (hardware
blackbox, BIOS tool, package state, QEMU build dir: all plain makedirs under
root's umask 027) - so libvirt-qemu stopped one level up. The operator fix
was `setfacl -m u:libvirt-qemu:x /var/lib/nivuus`.

These cases pin the package's own fix: every ancestor of the workdir that
the qemu user cannot traverse gains a named ACL entry granting it `x`, and
nothing else; one that already lets it through is left untouched.

Run: python3 console/tests/test_console_qemu_traverse.py
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
CONSOLE = HERE.parent
sys.path.insert(0, str(CONSOLE))
sys.path.insert(0, str(HERE))

import desk_agent_fixture  # noqa: E402

desk_agent_fixture.isolate()

import guest_steps as steps  # noqa: E402
import qemu_access  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


QEMU_UID = 64055


class FakeStat:
    def __init__(self, mode, uid=0):
        self.st_mode = 0o040000 | mode
        self.st_uid = uid


class FakeFs:
    """Directories with a mode, an owner and POSIX ACL entries.

    grant() behaves like qemu_access.grant_acl(): it adds the named entry and
    gives the mask `x` on top of what it (or, with no mask yet, the group
    entry) already allowed - never setfacl's union recomputation.
    """

    def __init__(self, dirs):
        self.dirs = {p: dict(d, users=dict(d.get("users", {})))
                     for p, d in dirs.items()}
        self.grants = []
        self.fail_grant = None
        self.grant_is_inert = False

    def stat(self, path):
        d = self.dirs[str(path)]
        return FakeStat(d["mode"], d.get("uid", 0))

    def read_acl(self, path):
        d = self.dirs[str(path)]
        mode = d["mode"]

        def bits(n):
            return ("r" if n & 4 else "-") + ("w" if n & 2 else "-") + (
                "x" if n & 1 else "-")
        lines = [f"user::{bits(mode >> 6 & 7)}"]
        lines += [f"user:{uid}:{perm}" for uid, perm in d["users"].items()]
        lines.append(f"group::{bits(mode >> 3 & 7)}")
        if d.get("mask") is not None:
            lines.append(f"mask::{d['mask']}\t#effective:x")
        lines.append(f"other::{bits(mode & 7)}")
        return "\n".join(lines) + "\n"

    def grant(self, path, uid):
        self.grants.append((str(path), uid))
        if self.fail_grant:
            raise self.fail_grant
        if self.grant_is_inert:
            return
        d = self.dirs[str(path)]
        d["users"][uid] = "--x"
        group = d["mode"] >> 3 & 7
        base = d.get("mask") or (("r" if group & 4 else "-")
                                 + ("w" if group & 2 else "-") + "-")
        d["mask"] = base[:2] + "x"


def field_tree():
    return {
        "/": {"mode": 0o755},
        "/var": {"mode": 0o755},
        "/var/lib": {"mode": 0o755},
        "/var/lib/nivuus": {"mode": 0o750},            # the 2026-11-30 state
        "/var/lib/nivuus/guest": {"mode": 0o751},
    }


def walk(fs, path="/var/lib/nivuus/guest", uid=QEMU_UID):
    qemu_access.grant_qemu_ancestor_traverse(
        pathlib.Path(path), uid, stat_fn=fs.stat, read_acl=fs.read_acl,
        grant_acl=fs.grant)


# --- 1. the field case: only the blocking ancestor gains the entry ------- #
fs = FakeFs(field_tree())
walk(fs)
check("ONLY /var/lib/nivuus, the 0750 ancestor, is granted - to qemu's uid",
      fs.grants, [("/var/lib/nivuus", QEMU_UID)])
check("and the grant is traverse only",
      fs.dirs["/var/lib/nivuus"]["users"], {QEMU_UID: "--x"})
check("the mode of /var/lib/nivuus is NOT widened",
      fs.dirs["/var/lib/nivuus"]["mode"], 0o750)

# Idempotent by observation: a second activation grants nothing.
walk(fs)
check("a second pass observes the entry and grants nothing",
      fs.grants, [("/var/lib/nivuus", QEMU_UID)])

# A later `chmod g-x` rewrites the mask, which silently neuters the named
# entry: an entry that exists is not an entry that works.
fs.dirs["/var/lib/nivuus"]["mask"] = "r--"
walk(fs)
check("an entry neutered by the mask is granted again",
      fs.grants[-1], ("/var/lib/nivuus", QEMU_UID))

# --- 2. what already lets qemu through is left alone --------------------- #
fs = FakeFs(dict(field_tree(), **{"/var/lib/nivuus": {"mode": 0o751}}))
walk(fs)
check("an ancestor with o+x is not touched", fs.grants, [])
fs = FakeFs(dict(field_tree(),
                 **{"/var/lib/nivuus": {"mode": 0o700, "uid": QEMU_UID}}))
walk(fs)
check("an ancestor qemu owns with u+x is not touched", fs.grants, [])
fs = FakeFs(dict(field_tree(), **{"/var/lib/nivuus": {
    "mode": 0o750, "users": {QEMU_UID: "--x"}, "mask": "r-x"}}))
walk(fs)
check("an ancestor already carrying an effective entry is not touched",
      fs.grants, [])
fs = FakeFs(dict(field_tree(), **{"/var/lib/nivuus": {
    "mode": 0o750, "users": {1234: "--x"}, "mask": "r-x"}}))
walk(fs)
check("another user's entry does not count for qemu",
      fs.grants, [("/var/lib/nivuus", QEMU_UID)])

# --- 3. a refusal names the directory, never a silent fallback ---------- #
fs = FakeFs(field_tree())
fs.fail_grant = subprocess.CalledProcessError(
    1, ["setfacl"], stderr="setfacl: /var/lib/nivuus: Operation not supported")
try:
    walk(fs)
    failures.append("a failing setfacl was not refused")
except steps.GuestBuildError as exc:
    check("a failed grant names the directory", "/var/lib/nivuus" in str(exc), True)
    check("and carries the tool's own reason",
          "Operation not supported" in str(exc), True)

fs = FakeFs(field_tree())
fs.grant_is_inert = True
try:
    walk(fs)
    failures.append("a grant that changed nothing was not refused")
except steps.GuestBuildError as exc:
    check("a grant that left qemu blocked is refused by name",
          "/var/lib/nivuus" in str(exc), True)


def no_getfacl(path):
    raise FileNotFoundError(2, "No such file or directory", "getfacl")


try:
    qemu_access.grant_qemu_ancestor_traverse(
        pathlib.Path("/var/lib/nivuus/guest"), QEMU_UID,
        stat_fn=FakeFs(field_tree()).stat, read_acl=no_getfacl,
        grant_acl=lambda p, u: None)
    failures.append("a missing getfacl was not refused")
except steps.GuestBuildError as exc:
    check("a missing ACL tool names the `acl` package", "acl" in str(exc), True)

# --- 4. the build step applies it, with the uid qemu runs as ------------- #
GIB = 1024 ** 3
ANSWERS = {
    "dedicated_nvme": "/dev/nvme1n1", "retro": False,
    "admin_password": "admin-password", "windows_iso": "/media/backup/ltsc.iso",
    "ltsc_key": "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
    "apollo_password": "apollo-password", "disk_mode": "wipe",
}


def fake_build(argv, *, env=None):
    out = pathlib.Path(argv[argv.index("--output") + 1])
    out.write_bytes(b"fake unattend iso")


with tempfile.TemporaryDirectory() as tmp:
    steps.windows_media_path(tmp).write_bytes(b"windows medium")
    walked = []
    build = {s.name: s for s in steps.plan_steps(
        dict(ANSWERS, guest_workdir=tmp), {}, tmp,
        virsh=lambda *a: subprocess.CompletedProcess(list(a), 1, "", ""),
        runner=fake_build, size_of=lambda d: 1000 * GIB,
        pci_address_of=lambda d: "0000:03:00.0",
        qemu_owner=lambda: (QEMU_UID, QEMU_UID), chown=lambda *a: None,
        definition_on_disk=lambda: False,
        grant_ancestors=lambda path, uid: walked.append((path, uid)),
    )}["build"]
    build.run()
    check("the build step walks the workdir's ancestors for qemu's uid",
          walked, [(pathlib.Path(tmp), QEMU_UID)])

# --- 5. the real tools, when this machine has them ----------------------- #
# getfacl/setfacl are what production runs; the fakes above cannot prove the
# argv. Skipped - and SAID so - where the acl package or ACL support is
# missing (the CI image ships neither guarantee).
if shutil.which("setfacl") and shutil.which("getfacl"):
    with tempfile.TemporaryDirectory() as tmp:
        parent = pathlib.Path(tmp) / "nivuus"
        (parent / "guest").mkdir(parents=True)
        os.chmod(parent, 0o750)

        def contained_stat(path):
            """Real stat inside the scratch tree; everything above it reads
            as o+x, so the REAL setfacl never touches a directory this suite
            does not own (TMPDIR is /tmp/user/0, 0700, on the reference host)."""
            if pathlib.Path(path) == parent or parent in pathlib.Path(path).parents:
                return os.stat(path)
            return FakeStat(0o755)

        acl_supported = True
        try:
            qemu_access.grant_qemu_ancestor_traverse(
                parent / "guest", QEMU_UID, stat_fn=contained_stat)
        except steps.GuestBuildError as exc:
            # Only a filesystem without ACLs is a skip; any other refusal -
            # a wrong argv, an unparsed output - is a failure.
            if "Operation not supported" not in str(exc):
                raise
            acl_supported = False
            print(f"(real-tool case skipped: {exc})")
        if acl_supported:
            acl = qemu_access.read_acl(parent)
            check("real setfacl: the named entry is traverse only",
                  f"user:{QEMU_UID}:--x" in acl, True)
            check("real setfacl: the mode bits for others are unchanged",
                  os.stat(parent).st_mode & 0o007, 0)
            qemu_access.grant_qemu_ancestor_traverse(
                parent / "guest", QEMU_UID, stat_fn=contained_stat,
                grant_acl=lambda p, u: failures.append(f"re-granted {p}"))
            # An operator narrows it after the fact: chmod rewrites the mask
            # to ---, the entry stops working, the next pass re-grants - and
            # must not hand the group back the r-x the operator removed.
            os.chmod(parent, 0o700)
            qemu_access.grant_qemu_ancestor_traverse(
                parent / "guest", QEMU_UID, stat_fn=contained_stat)
            check("real setfacl: a re-grant after chmod 700 adds x to the mask only",
                  "mask::--x" in qemu_access.read_acl(parent), True)
else:
    print("(real-tool case skipped: getfacl/setfacl not installed here)")

if failures:
    print(f"FAIL - {len(failures)} check(s):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK - qemu can walk to the workdir: one traverse-only ACL entry where "
      "an ancestor blocks it, nothing where none does")
