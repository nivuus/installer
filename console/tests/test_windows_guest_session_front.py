#!/usr/bin/env python3
"""What keeps a game in front of the stream (2026-12-14).

Two causes of "the game went back to the desktop", both measured on the guest:

* a session task started as `powershell.exe -WindowStyle Hidden` opens a
  console window in session 1, which takes the foreground from the game;
* a per-game Apollo entry started Steam as the desktop client, so whatever
  took the foreground left the desktop showing instead of Big Picture.

These checks read the sources: the guest cannot run here.

Run: python3 console/tests/test_windows_guest_session_front.py
"""
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
PROVISION = REPO / "console" / "guest" / "provision"
ASSETS = PROVISION / "assets"
sys.path.insert(0, str(REPO / "console" / "guest"))

import payload  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


def code(path):
    """The script without its comments: a comment naming the old command
    must not satisfy, nor fail, a check on what the script runs."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


# --- The windowless action ----------------------------------------------------
helper = code(ASSETS / "session-task.ps1")
check("the helper starts the console host, not powershell.exe",
      "-Execute 'conhost.exe'" in helper, True)
check("the console host runs headless",
      '"--headless powershell.exe' in helper, True)
check("the helper keeps the script's arguments",
      '$argument = "$argument $Arguments"' in helper, True)
check("the helper is ASCII (5.1 reads a BOM-less .ps1 in the ANSI code page)",
      (ASSETS / "session-task.ps1").read_bytes().isascii(), True)
check("the payload refuses to build without the helper",
      "provision/assets/session-task.ps1" in pathlib.Path(payload.__file__).read_text(encoding="utf-8"),
      True)

# Every stage that registers a session task goes through the helper, and none
# still hands powershell.exe to the scheduler.
for stage in ("30-steam.ps1", "34-gaming-services.ps1", "40-agent.ps1"):
    src = code(PROVISION / stage)
    check(f"{stage} dot-sources the helper",
          "provision\\assets\\session-task.ps1" in src, True)
    check(f"{stage} builds its action with New-SessionTaskAction",
          "New-SessionTaskAction -Script" in src, True)
    check(f"{stage} no longer schedules powershell.exe directly",
          "-Execute 'powershell.exe'" in src, False)
    check(f"{stage} dot-sources the helper before using it",
          src.find("session-task.ps1") < src.find("New-SessionTaskAction"), True)

# No other stage registers a task the old way either.
for stage in sorted(PROVISION.glob("*.ps1")):
    check(f"{stage.name} schedules no windowed powershell.exe",
          "-Execute 'powershell.exe'" in code(stage), False)

# --- Big Picture under every game ---------------------------------------------
launch = code(ASSETS / "steam-launch.ps1")
cold = launch[launch.rfind("if (Test-SteamHold)"):]
check("a cold start of a game opens Big Picture with the game URI",
      "-ArgumentList (@('-bigpicture') + $language + @('--', $Uri))" in cold, True)

# --- Steam's language, handed over once per Windows install --------------------
language = code(ASSETS / "steam-language.ps1")
check("steam-launch.ps1 loads the language helper from its own folder",
      ". (Join-Path $PSScriptRoot 'steam-language.ps1')" in launch, True)
check("the helper is ASCII", (ASSETS / "steam-language.ps1").read_bytes().isascii(), True)
_tail = launch[launch.rfind("$handover = Get-SteamLanguageHandover"):]
check("the handover is computed before the last STEAM.HOLD check, which still guards the launch",
      _tail.find("$handover = Get-SteamLanguageHandover") < _tail.find("if (Test-SteamHold) { return }"), True)
check("the witness is written only after Steam was started",
      _tail.find("else { Start-Process -FilePath $SteamExe }") < _tail.find("Set-SteamLanguageWitness $handover"), True)
check("options stay before '--' (after it Steam reads URIs only)",
      "$language + @('--', $Uri)" in _tail, True)
check("the language is read from the Windows user's own list, not assumed",
      "Get-WinUserLanguageList" in language, True)
check("the witness lives on C:, which a rebuild recreates",
      "$SteamLanguageWitness = 'C:\\nivuus\\state\\steam-language.txt'" in language, True)
for code_, name in [("'fr' = 'french'", "fr"), ("'pt-BR' = 'brazilian'", "pt-BR"),
                    ("'es-419' = 'latam'", "es-419"), ("'ko' = 'koreana'", "ko"),
                    ("'vi' = 'vietnamese'", "vi")]:
    check(f"Steam's documented code {name} is mapped", code_ in language, True)
check("Arabic is left out: Steam's UI cannot run in it",
      "'ar' =" in language, False)
running = launch[launch.find("if (Get-Process -Name 'steam'"):launch.rfind("if (-not (Test-Path $SteamExe))")]
game = running[running.find("if ($Mode -eq 'Game')"):]
check("a running Steam is put in Big Picture before the game is requested",
      0 <= game.find("steam://open/bigpicture") < game.find("'--', $Uri"), True)
check("the Big Picture request is handed over before the game's",
      "'steam://open/bigpicture' -Wait" in game, True)

debloat = (PROVISION / "45-debloat.ps1").read_text(encoding="utf-8")
for proto in ("ms-gamebar", "ms-gamebarservices", "ms-gamingoverlay"):
    check(f"{proto} is answered on purpose, so a pad connect asks nothing",
          proto in debloat, True)
check("the Game Bar links run a program that opens no window",
      "systray.exe" in debloat and "'NoOpenWith'" in debloat, True)
check("the handlers are machine-wide, not tied to one profile",
      "HKLM:\\SOFTWARE\\Classes\\$proto" in debloat, True)
check("an existing handler key is never recreated with New-Item -Force",
      'if (-not (Test-Path "$key\\shell\\open\\command"))' in debloat, True)

if failures:
    print("\n".join(failures))
    sys.exit(1)
print("ok")
