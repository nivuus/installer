# policy: allow-fr-file - ruled 2026-09-05 for retro_sync.py, reason below.
# Its comments and docstrings were moved here, unchanged, when retro_sync.py
# was split (docs/console-dettes.md, CI-1). Moving a line is not translating
# it: the translation stays tracked under CI-3, with the rest of the file.

"""The guest as a few gestures: the bounded WinRM transport and Guest.

Every call into the guest goes through _winrm_run(), which runs winrm_exec.py
as a child. WINRM_EXEC is read at call time from THIS module, so a test that
substitutes the child assigns retro_sync_guest.WINRM_EXEC. retro_sync.py
re-exports every name.
"""
from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath

from retro_sync_paths import RETRO_EXE

HERE = Path(__file__).resolve().parent
WINRM_EXEC = HERE / "winrm_exec.py"

# console/, for guest_secrets - the single source of the password path.
sys.path.insert(0, str(HERE.parent))
from guest_secrets import ADMIN_PASSWORD_FILE  # noqa: E402

_MISSING = 44  # sortie convenue de nos scripts PowerShell : « fichier absent »

# Every WinRM call is bounded. Without a bound, a command frozen in the guest
# (Steam's -shutdown on a modal dialog nobody can close, retro.exe blocked on a
# share) blocked this script for ever while HoldKeeper kept the Steam hold
# fresh, so Steam never came back. The default covers stop_steam, whose guest
# side waits at most ~50 s; the retro steps get their own budget, sync the
# largest since it downloads artwork game by game. These are ceilings for a
# step that is stuck, not estimates of a normal run.
WINRM_TIMEOUT_S = 180
RETRO_TIMEOUTS_S = {"identite": 180, "install": 1800, "scan": 900, "sync": 3600}
PIP_TIMEOUT_S = 900


class GuestError(RuntimeError):
    """L'invité est injoignable, ou une commande n'a pas rendu ce qu'il faut."""


class GuestTimeout(GuestError):
    """A guest call did not return within its bound; its client was killed."""


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _winrm_run(kind: str, script: str, guest_ip: str | None = None,
               timeout: float = WINRM_TIMEOUT_S):
    """Une commande dans l'invité, par le même chemin que testdomain.py.

    winrm_exec.py lit le mot de passe dans un fichier, jamais depuis argv :
    l'appeler en sous-processus, plutôt que d'importer pywinrm ici, garde ce
    secret hors de la table des processus de cet hôte.
    """
    env = {**os.environ, "LC_ALL": "C"}
    # The file activate's `secrets` step writes, unless the operator named
    # another one.
    env.setdefault("GUEST_PASS_FILE", ADMIN_PASSWORD_FILE)
    if guest_ip:
        env["GUEST_IP"] = guest_ip
    try:
        # The script goes on stdin ("-"), never argv: one argv string is
        # capped at 128 KiB, which a script carrying data exceeds.
        proc = subprocess.run([sys.executable, str(WINRM_EXEC), kind, "-"],
                              input=script, capture_output=True, text=True,
                              env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        # subprocess.run has killed the client. The command may still run in
        # the guest: the caller decides what to stop there.
        raise GuestTimeout(f"the guest did not answer within {timeout:g} s "
                           f"({kind}: {script[:120]!r})") from None
    return proc.returncode, proc.stdout, proc.stderr


class Guest:
    """L'invité, vu comme quelques gestes plutôt que comme du PowerShell.

    Tout ce qui traverse WinRM voyage en base64 : la sortie de PowerShell 5.1
    passe par la page de code de la console (CP850 ici), et le rapport de
    `retro` est accentué. Sans cela le témoin DURABLE recevrait du mojibake,
    et personne ne le corrigerait six mois plus tard.
    """

    def __init__(self, run=_winrm_run, guest_ip: str | None = None,
                 retro_exe: str = RETRO_EXE):
        self._run = run
        self._guest_ip = guest_ip
        self.retro_exe = retro_exe

    def ps(self, script: str, timeout: float = WINRM_TIMEOUT_S):
        return self._run("ps", script, self._guest_ip, timeout=timeout)

    def exists(self, path: str) -> bool:
        rc, out, err = self.ps(
            f"if (Test-Path -LiteralPath {_ps_quote(path)}) "
            f"{{ exit 0 }} else {{ exit {_MISSING} }}")
        if rc == _MISSING:
            return False
        if rc != 0:
            raise GuestError(f"impossible de tester {path} dans l'invité : "
                             f"{(err or out).strip()}")
        return True

    def read_text(self, path: str) -> str | None:
        """Le contenu du fichier, ou None s'il n'existe pas."""
        rc, out, err = self.ps(
            f"$p = {_ps_quote(path)}; "
            f"if (-not (Test-Path -LiteralPath $p)) {{ exit {_MISSING} }}; "
            "[Console]::Out.Write("
            "[Convert]::ToBase64String([System.IO.File]::ReadAllBytes($p)))")
        if rc == _MISSING:
            return None
        if rc != 0:
            raise GuestError(f"lecture de {path} impossible dans l'invité : "
                             f"{(err or out).strip()}")
        return base64.b64decode("".join(out.split())).decode("utf-8", "replace")

    def write_text(self, path: str, text: str) -> None:
        blob = base64.b64encode(text.encode("utf-8")).decode("ascii")
        parent = str(Path(path.replace("\\", "/")).parent).replace("/", "\\")
        rc, out, err = self.ps(
            f"New-Item -ItemType Directory -Force -Path {_ps_quote(parent)} "
            "| Out-Null; "
            f"[System.IO.File]::WriteAllBytes({_ps_quote(path)}, "
            f"[Convert]::FromBase64String({_ps_quote(blob)}))")
        if rc != 0:
            raise GuestError(f"écriture de {path} impossible dans l'invité : "
                             f"{(err or out).strip()}")

    def remove(self, path: str) -> None:
        rc, out, err = self.ps(
            f"Remove-Item -LiteralPath {_ps_quote(path)} -Force "
            "-ErrorAction SilentlyContinue")
        if rc != 0:
            raise GuestError(f"suppression de {path} impossible dans "
                             f"l'invité : {(err or out).strip()}")

    def execute(self, commande: str, quoi: str,
                timeout: float = WINRM_TIMEOUT_S):
        """(code de sortie, sortie) d'une commande de l'invité, sans mojibake.

        PYTHONUTF8/PYTHONIOENCODING et OutputEncoding sont posés ENSEMBLE :
        le premier décide de ce que Python écrit, le second de ce que
        PowerShell croit lire. Un seul des deux laisse le rapport accentué
        illisible dans le témoin.

        `quoi` ne sert qu'aux messages d'erreur : ils sont lus depuis un
        canapé, et « la commande n'a jamais démarré » doit nommer LAQUELLE.
        """
        rc, out, err = self.ps(
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'; "
            f"$sortie = & {commande} 2>&1 | Out-String; "
            "$code = $LASTEXITCODE; "
            "[Console]::Out.Write(\"EXIT=$code`n\"); "
            "[Console]::Out.Write([Convert]::ToBase64String("
            "[System.Text.Encoding]::UTF8.GetBytes($sortie)))",
            timeout=timeout)
        tete, _, corps = out.partition("\n")
        if not tete.startswith("EXIT="):
            raise GuestError(
                f"l'invité n'a pas rendu le code de sortie de `{quoi}` "
                f"(WinRM a rendu {rc}) : {(err or out).strip()[:400]}")
        rapport = base64.b64decode("".join(corps.split())).decode("utf-8", "replace")
        brut = tete[len("EXIT="):].strip()
        try:
            return int(brut), rapport
        except ValueError:
            # $LASTEXITCODE vide (la commande n'a jamais démarré) rend
            # « EXIT= » : une trace Python ici serait illisible depuis un
            # canapé, alors que la cause tient en une phrase.
            raise GuestError(
                f"`{quoi}` n'a pas rendu de code de sortie exploitable "
                f"({brut!r}) : la commande n'a probablement jamais démarré "
                f"dans l'invité. {rapport.strip()[:400]}") from None

    def retro(self, args):
        """`retro <args>` dans l'invité : (code de sortie, rapport)."""
        quoted = " ".join(_ps_quote(a) for a in args)
        try:
            return self.execute(f"{_ps_quote(self.retro_exe)} {quoted}",
                                f"retro {' '.join(args)}",
                                timeout=RETRO_TIMEOUTS_S.get(args[0], WINRM_TIMEOUT_S))
        except GuestTimeout as exc:
            # Killing the client left retro running in the guest, and it could
            # still write shortcuts.vdf once the hold is gone and Steam is
            # back. Stop its process tree (the console-script launcher and its
            # python child) before the caller removes the hold.
            raise GuestTimeout(f"{exc}; {self._stop_retro()}") from None

    def _stop_retro(self) -> str:
        image = PureWindowsPath(self.retro_exe).name
        try:
            rc, out, err = self.ps(f"taskkill /F /T /IM {_ps_quote(image)}")
        except GuestError as exc:
            return f"stopping {image} in the guest failed too: {exc}"
        if rc == 0:
            return f"{image} was stopped in the guest"
        return (f"{image} could not be stopped in the guest (taskkill {rc}): "
                f"{(err or out).strip()[:200]}")
