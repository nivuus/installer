# policy: allow-fr-file - ruled 2026-09-05 for retro_sync.py, reason below.
# Its comments and docstrings were moved here, unchanged, when retro_sync.py
# was split (docs/console-dettes.md, CI-1). Moving a line is not translating
# it: the translation stays tracked under CI-3, with the rest of the file.

"""The Steam window: the streaming session, the steam.hold sentinel, Steam's stop.

The gestures retro_sync.synchronise() makes around `retro sync`, in the order
its docstring explains; the order itself stays in synchronise().
retro_sync.py re-exports every name.
"""
from __future__ import annotations

import datetime
import sys
import threading

from retro_sync_guest import GuestError, _ps_quote
from retro_sync_paths import HOLD_FILE, HOLD_MAX_AGE_S, SESSION_SCRIPT, STEAM_EXE

# La sentinelle expire au bout de HOLD_MAX_AGE_S, pour qu'un hôte qui disparaît
# en cours de route ne prive pas indéfiniment de Steam une console sans clavier
# ni écran. Une synchronisation qui dure plus longtemps que ça n'a rien
# d'anormal — l'artwork se télécharge jeu par jeu — donc on la rajeunit
# pendant qu'elle travaille : l'expiration continue de protéger contre un hôte
# MORT, sans se déclencher contre un hôte VIVANT.
HOLD_TOUCH_INTERVAL_S = 60


def streaming_session(guest) -> str | None:
    """Ce qui identifie la session de streaming en cours, ou None.

    Apollo SUIT steam-session.ps1 pendant toute la session (apps.json.j2) : le
    processus existe tant que quelqu'un joue, et disparaît avec la session.
    """
    rc, out, err = guest.ps(
        "$p = @(Get-CimInstance Win32_Process -Filter "
        "\"Name = 'powershell.exe'\" -ErrorAction SilentlyContinue | "
        f"Where-Object {{ $_.CommandLine -like '*{SESSION_SCRIPT}*' }}); "
        "if ($p.Count -eq 0) { [Console]::Out.Write('aucune') } else { "
        "[Console]::Out.Write(($p | ForEach-Object "
        "{ \"PID $($_.ProcessId) depuis $($_.CreationDate)\" }) -join ' ; ') }")
    if rc != 0:
        raise GuestError("impossible de savoir si une session de streaming est "
                         f"en cours : {(err or out).strip()}")
    marque = out.strip()
    return None if marque in ("", "aucune") else marque


def session_refusal(session: str | None, force: bool) -> str | None:
    """Le motif de refus quand quelqu'un joue, ou None.

    C'est le seul chemin de ce script qui laisse la console dans un état PIRE
    qu'avant, et il ne se répare pas tout seul : arrêter Steam coupe la partie
    en cours et tout jeu lancé depuis lui, et rien ne le relance avant la
    prochaine connexion. C'est une commande manuelle, donc l'opérateur doit
    pouvoir passer outre — mais en sachant ce qu'il interrompt.
    """
    if session is None:
        return None
    if force:
        return None
    return (f"une session de streaming est EN COURS ({session}). "
            "Synchroniser arrêterait Steam, donc la partie en cours et tout "
            "jeu lancé depuis lui, sans prévenir personne — et rien ne le "
            "relancera avant la prochaine connexion Moonlight. Attendre la fin "
            "de la session, ou relancer avec --force en connaissance de cause.")


def warn_session(session: str | None, force: bool) -> None:
    if session is not None and force:
        print(f"avertissement : --force donné alors qu'une session de "
              f"streaming est en cours ({session}) ; Steam va être arrêté et "
              "la partie en cours perdue.", file=sys.stderr)


def place_hold(guest) -> None:
    """La sentinelle qui empêche steam-launch.ps1 de relancer Steam."""
    guest.write_text(HOLD_FILE,
                     "pose par retro_sync.py (hote) le "
                     + datetime.datetime.now().astimezone().isoformat())


def touch_hold(guest) -> None:
    guest.write_text(HOLD_FILE,
                     "rajeunie par retro_sync.py (hote) le "
                     + datetime.datetime.now().astimezone().isoformat())


def remove_hold(guest) -> None:
    guest.remove(HOLD_FILE)


class HoldKeeper:
    """Rajeunit la sentinelle tant que la synchronisation travaille.

    Le fil est démon et s'arrête sur l'événement : si CE processus meurt, plus
    rien ne rajeunit la sentinelle et elle expire d'elle-même — l'expiration
    protège toujours contre un hôte disparu, jamais contre un hôte occupé.
    """

    def __init__(self, guest, interval: float = HOLD_TOUCH_INTERVAL_S,
                 toucher=touch_hold):
        self._guest = guest
        self._interval = interval
        self._toucher = toucher
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._boucle, daemon=True)

    def _boucle(self):
        while not self._stop.wait(self._interval):
            try:
                self._toucher(self._guest)
            except Exception as exc:  # noqa: BLE001 - jamais fatal
                print(f"avertissement : la sentinelle n'a pas pu être "
                      f"rajeunie ({exc}) ; elle expire dans "
                      f"{HOLD_MAX_AGE_S} s", file=sys.stderr)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        # Join: a touch_hold in flight would otherwise write the hold again
        # after remove_hold. Each touch is bounded by WINRM_TIMEOUT_S.
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()


def stop_steam(guest) -> str:
    """Arrête Steam, proprement d'abord, et rend ce qui s'est réellement passé.

    `-shutdown` laisse Steam écrire son propre shortcuts.vdf AVANT que la
    synchronisation ne le réécrive ; le tuer d'emblée ferait perdre ce que le
    propriétaire a fait dans Steam depuis son dernier démarrage. La force
    n'arrive qu'après, pour ne pas rester bloqué sur une fenêtre modale que
    personne ne peut fermer sur une console sans clavier.

    L'invité RELIT la table des processus après la terminaison forcée plutôt
    que d'annoncer son succès : un Steam encore vivant réécrirait
    shortcuts.vdf à sa fermeture, et la synchronisation serait perdue en
    silence — le message doit venir d'ici, pas du paquet, et avant l'écriture.
    """
    rc, out, err = guest.ps(
        f"$exe = {_ps_quote(STEAM_EXE)}; "
        "$exeEtat = if (Test-Path -LiteralPath $exe) { 'present' } "
        "else { 'absent' }; $etat = 'absent'; "
        "if (Get-Process -Name 'steam' -ErrorAction SilentlyContinue) { "
        "  $etat = 'propre'; "
        "  if ($exeEtat -eq 'present') "
        "{ Start-Process -FilePath $exe -ArgumentList '-shutdown' }; "
        "  $limite = (Get-Date).AddSeconds(45); "
        "  while ((Get-Date) -lt $limite -and "
        "(Get-Process -Name 'steam' -ErrorAction SilentlyContinue)) "
        "{ Start-Sleep -Seconds 2 }; "
        "  if (Get-Process -Name 'steam' -ErrorAction SilentlyContinue) { "
        "    $etat = 'force'; "
        "    Get-Process -Name 'steam' -ErrorAction SilentlyContinue | "
        "Stop-Process -Force -ErrorAction SilentlyContinue; "
        "    Start-Sleep -Seconds 2; "
        "    if (Get-Process -Name 'steam' -ErrorAction SilentlyContinue) "
        "{ $etat = 'vivant' } } }; "
        "[Console]::Out.Write(\"steam=$etat exe=$exeEtat\")")
    if rc != 0:
        raise GuestError(f"impossible d'arrêter Steam dans l'invité : "
                         f"{(err or out).strip()}")
    etats = dict(m.split("=", 1) for m in out.split() if "=" in m)
    etat, exe = etats.get("steam"), etats.get("exe")
    if exe == "absent":
        # Le chemin d'ici ne désigne plus le Steam de la console : l'arrêt
        # propre n'a pas pu être demandé, et seule la force a agi.
        print(f"avertissement : {STEAM_EXE} est introuvable dans l'invité ; "
              "l'arrêt propre n'a pas pu être demandé et Steam n'a été arrêté "
              "que par la force — ce qu'il n'avait pas encore écrit est perdu.",
              file=sys.stderr)
    if etat == "vivant":
        raise GuestError(
            "Steam est TOUJOURS en cours après l'arrêt propre puis la "
            "terminaison forcée : synchroniser maintenant serait perdu, "
            "puisqu'il réécrirait shortcuts.vdf à sa fermeture. Rien n'a été "
            "écrit ; chercher ce qui le maintient en vie.")
    if etat is None:
        raise GuestError(f"l'invité n'a pas dit ce qu'il est advenu de Steam : "
                         f"{out.strip()[:200]!r}")
    print({"absent": "Steam ne tournait pas",
           "propre": "Steam s'est arrêté proprement (-shutdown)",
           "force": "Steam n'a pas répondu au -shutdown et a été terminé de "
                    "force"}[etat])
    return etat
