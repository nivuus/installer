#!/usr/bin/env python3
"""Encoding of what comes back from the guest over WinRM.

MEASURED 2026-08-29, and the reason this suite exists. Reading the guest's
own DuckStation settings.ini through winrm_exec.py returned

    ; A%crit par A� retro A�. Ce fichier n'est posAc que s'il est absent

while the same file, pulled as raw bytes and decoded here, is clean UTF-8:

    ; Écrit par « retro ». Ce fichier n'est posé que s'il est absent

The file was never corrupt - the READBACK was. Two independent halves, and
only fixing both gives the line above:

1. TRANSPORT, fixed here. PowerShell encodes stdout in the guest's ANSI code
   page; winrm_exec decodes it as UTF-8. Every non-ASCII byte is mangled.
   Setting [Console]::OutputEncoding makes the guest emit UTF-8, which is
   what the decode already assumes.
2. READING, which belongs to the caller and cannot be fixed here. Windows
   PowerShell 5.1's Get-Content reads a BOM-less file as ANSI, so a UTF-8
   file is already wrong as a string BEFORE any transport. Callers pass
   -Encoding UTF8. The docstring of winrm_exec says so.

This matters beyond cosmetics: this repository writes its guest-side
comments in French, so a measurement that reads them back sees garbage and
may "fix" a file that was never broken.

Run: python3 console/tests/test_windows_guest_winrm_exec.py
"""
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "console" / "guest"))

import winrm_exec  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


def check_in(label, needle, haystack):
    if needle not in haystack:
        failures.append(f"{label}: {needle!r} absent de {haystack!r}")


sys.path.insert(0, str(REPO / "console" / "tests"))
import winrm_fake  # noqa: E402


def lancer(argv, tmp_pass):
    """Runs main() against the fake pywinrm; what reached the guest."""
    rec, _, _ = winrm_fake.run_main(winrm_exec, argv, tmp_pass)
    return rec


import tempfile  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    tmp_pass = pathlib.Path(d) / "windows-admin.pass"
    tmp_pass.write_text("motdepasse\n")

    # --- Le preambule d'encodage, la moitie transport -----------------------
    rec = lancer(["winrm_exec.py", "ps", "hostname"], tmp_pass)
    ps = winrm_exec.BOOTSTRAP_PS
    check_in("la commande ps force la sortie en UTF-8",
             "[Console]::OutputEncoding = [Text.Encoding]::UTF8", ps)
    # Le preambule precede la commande : pose apres, il ne servirait a rien,
    # la sortie etant deja encodee quand il s'executerait.
    check("the preamble comes BEFORE the script read from stdin",
          ps.index("OutputEncoding") < ps.index("[Console]::In"), True)
    check_in("the requested command travels on stdin", "hostname", rec.stdin_text())

    # --- Les arguments multiples restent joints -----------------------------
    rec = lancer(["winrm_exec.py", "ps", "Get-Item", "C:\\nivuus"], tmp_pass)
    check_in("les arguments multiples sont joints", "Get-Item C:\\nivuus",
             rec.stdin_text())

    # --- cmd : chcp, parce que [Console] n'existe pas la-bas ----------------
    rec = lancer(["winrm_exec.py", "cmd", "hostname"], tmp_pass)
    check_in("la commande cmd bascule en page de code 65001",
             "chcp 65001", rec.command_lines[0])
    check_in("la commande demandee suit chcp", "hostname", rec.command_lines[0])

    # --- La moitie LECTURE est dite au caller, pas silencieuse --------------
    doc = winrm_exec.__doc__ or ""
    check_in("le docstring avertit du piege Get-Content", "-Encoding UTF8", doc)

    # --- No PowerShell script rides the guest's command line --------------- #
    # Production, 2026-12-01: retro_sync.py's witness (28-line header plus an
    # 11-line report, ~2.4 KB) failed with "The command line is too long."
    # because run_ps put the whole script on cmd.exe's 8191-character line.
    # A script ten times larger, non-ASCII included, must reach the guest
    # intact while every command line stays the same fixed bootstrap.
    big = "[Console]::Out.Write('" + "\u00e9t\u00e9 \u2713 " * 3000 + "')"
    rec = lancer(["winrm_exec.py", "ps", big], tmp_pass)
    check("a large script: one command line only", len(rec.command_lines), 1)
    check("a large script: the command line fits cmd.exe",
          all(len(c) <= winrm_fake.CMD_LINE_MAX for c in rec.command_lines), True)
    check("a large script: the command line does not grow with it",
          rec.command_lines == lancer(["winrm_exec.py", "ps", "x"], tmp_pass).command_lines,
          True)
    check("a large script: stdin carries it byte for byte, then the exit rule",
          rec.stdin_text(), big + winrm_exec.EXIT_STATUS_TRAILER)
    check("a large script: sent in bounded chunks",
          all(len(c) <= winrm_exec.STDIN_CHUNK for c, _ in rec.stdin), True)
    check("a large script: stdin is closed on the last chunk, and only there",
          [end for _, end in rec.stdin], [False] * (len(rec.stdin) - 1) + [True])
    check("a large script: the shell is closed", rec.closed_shells, 1)
    check("the exit rule sits on its own line (a trailing comment cannot eat it)",
          winrm_exec.EXIT_STATUS_TRAILER.startswith("\n"), True)


# --- Client-side failures are classified, never all "cannot reach" -------- #
# A wrong password (HTTP 401) used to print "cannot reach guest", which the
# consumers read as a network problem. The exception classes are pywinrm's
# and requests' own (winrm.exceptions, requests.exceptions in pywinrm 0.5).
import contextlib  # noqa: E402
import io  # noqa: E402

import requests  # noqa: E402
from winrm import exceptions as winrm_errors  # noqa: E402


def lancer_echec(exc, tmp_pass):
    """Runs main() with a session whose call raises `exc`; (rc, stderr)."""

    class RaisingProtocol:
        def open_shell(self):
            raise exc

    class RaisingSession:
        def __init__(self, url, auth, transport, server_cert_validation):
            self.protocol = RaisingProtocol()

    class RaisingWinrm:
        Session = RaisingSession

    vrai, vrai_argv, vrai_pass = winrm_exec.winrm, sys.argv, winrm_exec.PASS_FILE
    winrm_exec.winrm = RaisingWinrm
    winrm_exec.PASS_FILE = str(tmp_pass)
    sys.argv = ["winrm_exec.py", "ps", "hostname"]
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            rc = winrm_exec.main()
    finally:
        winrm_exec.winrm, sys.argv, winrm_exec.PASS_FILE = vrai, vrai_argv, vrai_pass
    return rc, err.getvalue()


CASES = [
    ("connection refused", requests.exceptions.ConnectionError("refused"),
     winrm_exec.UNREACHABLE_PREFIX, winrm_exec.EXIT_UNREACHABLE),
    ("connect timeout", requests.exceptions.ConnectTimeout("timed out"),
     winrm_exec.UNREACHABLE_PREFIX, winrm_exec.EXIT_UNREACHABLE),
    ("read timeout", requests.exceptions.ReadTimeout("timed out"),
     winrm_exec.UNREACHABLE_PREFIX, winrm_exec.EXIT_UNREACHABLE),
    ("credentials rejected (401)",
     winrm_errors.InvalidCredentialsError("the specified credentials were rejected"),
     winrm_exec.AUTH_PREFIX, winrm_exec.EXIT_AUTH),
    ("HTTP 500 from the WinRM service",
     winrm_errors.WinRMTransportError("http", 500, "boom"),
     winrm_exec.PROTOCOL_PREFIX, winrm_exec.EXIT_PROTOCOL),
    ("WS-Management fault",
     winrm_errors.WSManFaultError(500, "m", "r", "fault reason"),
     winrm_exec.PROTOCOL_PREFIX, winrm_exec.EXIT_PROTOCOL),
]
with tempfile.TemporaryDirectory() as d:
    tmp_pass = pathlib.Path(d) / "windows-admin.pass"
    tmp_pass.write_text("motdepasse\n")
    for label, exc, prefix, code in CASES:
        rc, err = lancer_echec(exc, tmp_pass)
        check(f"{label}: exit code", rc, code)
        check(f"{label}: stderr prefix", err.startswith(prefix), True)
        check(f"{label}: the password never appears", "motdepasse" in err, False)

prefixes = [winrm_exec.UNREACHABLE_PREFIX, winrm_exec.AUTH_PREFIX,
            winrm_exec.PROTOCOL_PREFIX]
codes = [winrm_exec.EXIT_UNREACHABLE, winrm_exec.EXIT_AUTH, winrm_exec.EXIT_PROTOCOL]
check("the three prefixes are distinct", len(set(prefixes)), 3)
check("no prefix is a prefix of another",
      any(a != b and a.startswith(b) for a in prefixes for b in prefixes), False)
check("the three exit codes are distinct", len(set(codes)), 3)

if failures:
    print(f"FAIL ({len(failures)})")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("OK - winrm_exec encoding tests passed")
