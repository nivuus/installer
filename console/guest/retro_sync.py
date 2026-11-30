#!/usr/bin/env python3

# policy: allow-fr-file - ruled 2026-09-05, reason below.
# This marker is the escape hatch the socle PROVIDES, and it requires a
# written reason: it is a named, dated exception, not the control being
# lowered. The real translation is tracked in docs/console-dettes.md
# under CI-3.
# 291 flagged lines, and the header is LOAD-BEARING: it is the reference
# document for the retro synchronisation sequence - the five gestures and
# why exactly that order. Translating it in passing, during a CI repair,
# would edit the meaning of a reference while fixing something else.

"""Synchronise la bibliothèque rétro de la console, depuis l'hôte.

C'est la PREMIÈRE synchronisation, et toutes les suivantes. L'étape 32 du
provisionnement (`32-retro.ps1`) installe les émulateurs mais ne synchronise
jamais : les partages ne sont montés qu'à l'étape 35, donc `G:\\ROMs` n'existe
pas encore quand elle tourne, et le manifeste du propriétaire
(`G:\\retro\\emulators.toml`) n'est pas lisible non plus. Ce script reprend là où
elle s'arrête, une fois la console prête.

LA SÉQUENCE, ET POURQUOI ELLE EST DANS CET ORDRE :

 1. `retro install`, AVEC le manifeste utilisateur cette fois. C'est aussi la
    réparation d'une installation partielle : une URL morte chez un éditeur
    n'emporte pas le provisionnement (l'étape 32 avertit sans bloquer), donc
    c'est ici qu'on rejoue.
 2. le témoin durable est RAFRAÎCHI avec le résultat de ce passage. Sans cela
    un « partial » survivrait à sa propre réparation, et l'installation
    réparée resterait indéfiniment refusée.
 3. `retro scan`, hors sentinelle : il ne touche pas à Steam, et le tenir hors
    de la fenêtre de retenue garde celle-ci aussi courte que possible.
 4. la sentinelle `steam.hold`, PUIS l'arrêt de Steam, PUIS `retro sync`. Cet
    ordre-là exactement : c'est `steam-launch.ps1` qui relance Steam à chaque
    session Moonlight, et il ne consulte la sentinelle qu'au moment de lancer.
    Arrêter Steam avant de poser la sentinelle laisserait une session ouvrir
    un Steam qui réécrirait `shortcuts.vdf` à sa fermeture — la synchronisation
    serait perdue sans le moindre message.
 5. le retrait de la sentinelle, dans un `finally`, quoi qu'il arrive.

CE QUI EST REFUSÉ, ET POURQUOI C'EST LE CŒUR DE CE SCRIPT :

`retro scan` fabrique les chemins d'exécutables depuis le MANIFESTE sans
vérifier qu'ils existent, et la garde de racine de `retro sync` les accepte
puisqu'ils sont bien sous la racine d'émulation. Synchroniser après une
installation partielle produirait donc, sans autre protection, une
bibliothèque peuplée d'entrées qui ne démarrent pas — cassé, pas absent, et
c'est le propriétaire qui le découvre depuis son canapé.

C'est pourquoi l'appel à `retro scan` ci-dessous passe `--emulation-root-local`
: donné, `retro` vérifie lui-même que chaque exécutable existe et ignore (en
le signalant) les systèmes dont l'émulateur manque. `retro scan` tourne DANS
l'invité (`Guest.retro`, via WinRM) : « cette machine » et « la console », du
point de vue de la commande qui tourne réellement, désignent donc le MÊME
disque — la valeur passée est celle de `--emulation-root`, pas un chemin côté
hôte. Retirer ce paramètre rendrait ce correctif inerte en silence ; un test
de `test_windows_guest_retro_sync.py` épingle sa présence et sa valeur.

Cette vérification est une défense EN PROFONDEUR, pas la première ligne : le
témoin durable ci-dessous refuse de synchroniser AVANT même que `scan` ne
tourne dès qu'un passage n'est pas « ok » (y compris « partial »).

D'où le témoin durable que l'étape 32 laisse sur le volume persistant
(`D:\\state\\retro.status`, écrit par `provision/assets/retro-status.ps1`, qui
inscrit son propre contrat en tête du fichier produit). Seul « ok » autorise la
synchronisation ; « disabled » dit qu'il n'y a pas de rétrogaming sur cette
console, ce qui n'est pas une panne. Ce script le lit AVANT de synchroniser, et
refuse en nommant ce qu'il dit.

IL REFUSE ENFIN UNE CONSOLE QUI N'EXÉCUTE PAS LE PAQUET LIVRÉ ICI. Deux roues
peuvent porter le même « 0.1.0 » sans contenir le même code, et `pip install
--upgrade` ne réinstalle alors RIEN : un correctif écrit, testé et commité dans
`packages/retro` pouvait rester sans le moindre effet sur la machine, et
l'erreur obtenue décrivait le symptôme d'origine — exactement comme si le
correctif était faux (dette D6). La roue porte désormais une version qui bouge ;
ce script l'oppose à ce que `retro identite` répond là-bas, AVANT le premier
téléchargement, et REFUSE l'écart. Refuser plutôt que signaler, parce que D6
existe précisément parce que rien n'a arrêté personne. Le remède tient en une
option : `--reinstaller-le-paquet`. Ne trouver aucune roue de référence n'est
PAS un écart : c'est dit, et ça laisse passer.

LE RETROGAMING EST OPTIONNEL. Sur une console où il n'a pas été demandé, ce
script le DIT et sort en succès, au lieu d'échouer sur une commande
introuvable.

IL REFUSE AUSSI DE COUPER UNE PARTIE EN COURS. Arrêter Steam pendant une
session de streaming coupe le jeu du propriétaire sans un mot, et rien ne
relance Steam avant sa prochaine connexion : c'est le seul geste de ce script
qui laisse la console dans un état PIRE qu'avant, et il ne se répare pas tout
seul. `--force` passe outre, en le disant.

Usage :
    python3 retro_sync.py [--guest-ip 192.168.3.2] [--steamgriddb-key CLE]
    python3 retro_sync.py --reinstaller-le-paquet   # quand le refus 8 tombe

Codes de sortie : 0 succès (ou fonctionnalité non activée), 2 invité
injoignable, 3 rétrogaming introuvable ou témoin absent, 4 le témoin refuse la
synchronisation, 5 le scan a échoué, 6 la synchronisation a échoué, 7 une
session de streaming est en cours, 8 la console exécute une autre construction
du paquet retro que celle livrée par cet hôte.

A guest call that outlives its bound (WINRM_TIMEOUT_S, RETRO_TIMEOUTS_S) is an
error like an unreachable guest (exit 2): the client is killed, a stuck retro
step is stopped in the guest, and the Steam hold is removed.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# The sequence's gestures and contracts live in five modules beside this one,
# split along what each one is about (docs/console-dettes.md, CI-1):
#
#   retro_sync_paths.py     what the guest carries (data only, the leaf)
#   retro_sync_guest.py     the bounded WinRM transport and Guest
#   retro_sync_witness.py   the durable witness: read, judge, rewrite
#   retro_sync_identity.py  which retro build the console runs, and the remedy
#   retro_sync_steam.py     the streaming session, the hold, Steam's stop
#
# Every name re-exported below lived here before the split: the suites and
# agent_sync_guest.py still reach them through this module. synchronise()
# stays in this file, because its order is the property to preserve and the suite
# reads it from this file.
from retro_sync_guest import (  # noqa: F401
    ADMIN_PASSWORD_FILE, HERE, PIP_TIMEOUT_S, RETRO_TIMEOUTS_S, WINRM_EXEC, WINRM_TIMEOUT_S,
    _MISSING, Guest, GuestError, GuestTimeout, _ps_quote, _winrm_run)
from retro_sync_identity import (  # noqa: F401
    GUEST_WHEELS, HOST_WHEELS_SHARE, PACKAGE_UNKNOWN, PYTHON_EXE, WHEELHOUSE,
    copier_roues, ecart_identite, identite_invitee, identite_roue,
    reinstaller_paquet)
from retro_sync_paths import (  # noqa: F401
    BIOS_ROOT, DATABASES, EMULATION_ROOT, HOLD_FILE, HOLD_MAX_AGE_S, INVENTORY,
    RETRO_EXE, ROMS_ROOT, RUN_FILE, RUN_UNKNOWN, SESSION_SCRIPT, STATUS_FILE,
    STEAM_EXE, STEAM_ROOT, USER_MANIFEST, USER_PROFILES)
from retro_sync_steam import (  # noqa: F401
    HOLD_TOUCH_INTERVAL_S, HoldKeeper, place_hold, remove_hold,
    session_refusal, stop_steam, streaming_session, touch_hold, warn_session)
from retro_sync_witness import (  # noqa: F401
    HOST_NOTE, MAX_REPORT_CHARS, MAX_REPORT_LINES, STATUS_DISABLED,
    STATUS_MANIFEST_UNREADABLE, STATUS_OK, STATUS_PARTIAL, cap_report,
    format_witness, install_status, parse_witness, read_run_id,
    refresh_witness, sync_refusal)


# --------------------------------------------------------------------------
# La séquence.
# --------------------------------------------------------------------------

def synchronise(guest, cfg) -> int:
    run_courant = read_run_id(guest)
    temoin = guest.read_text(STATUS_FILE)
    _, cles, _ = parse_witness(temoin) if temoin else ([], {}, [])
    status_lu = cles.get("status")

    # Le rétrogaming est OPTIONNEL. Un témoin qui dit « disabled » POUR CE
    # PASSAGE est la parole même du propriétaire : on ne rejoue pas une
    # installation qu'il n'a pas demandée, et on ne remplace pas son choix par
    # un « ok » en rafraîchissant le témoin par-dessus.
    if status_lu == STATUS_DISABLED and cles.get("run") == run_courant:
        print("le rétrogaming n'est pas activé sur cette console : le témoin "
              f"{STATUS_FILE} dit « disabled » pour le passage courant "
              f"({run_courant}). Rien à synchroniser. Pour l'activer : cocher "
              "l'option dans l'assistant, puis reconstruire la machine "
              "virtuelle.")
        return 0

    # Sur une console où il n'a pas été demandé il n'y a pas de `retro.exe`,
    # et lancer la séquence échouerait sur une commande introuvable — un
    # message qui ressemble à une panne alors que c'est un choix. On regarde
    # donc AVANT de lancer quoi que ce soit.
    if not guest.exists(cfg.retro_exe):
        if status_lu == STATUS_DISABLED or temoin is None:
            dit = ("le témoin dit « disabled »" if status_lu == STATUS_DISABLED
                   else "aucun témoin de l'étape 32 n'existe sur ce volume")
            print("le rétrogaming n'est pas activé sur cette console : "
                  f"{cfg.retro_exe} n'existe pas et {dit}. Rien à "
                  "synchroniser. Pour l'activer : cocher l'option dans "
                  "l'assistant, puis reconstruire la machine virtuelle.")
            return 0
        print(f"error: {cfg.retro_exe} est absent alors que le témoin dit "
              f"« {status_lu} » : le paquet retro n'a pas fini de s'installer. "
              r"Lire C:\nivuus\provision.log, puis rejouer l'étape 32.",
              file=sys.stderr)
        return 3

    # Quelqu'un joue-t-il ? On demande AVANT le premier téléchargement : un
    # refus qui arrive après dix minutes d'installation est un refus qui
    # arrive trop tard. La question est reposée juste avant d'arrêter Steam,
    # parce qu'une session peut commencer entre-temps.
    session = streaming_session(guest)
    refus = session_refusal(session, cfg.force)
    if refus is not None:
        print(f"error: {refus}", file=sys.stderr)
        return 7
    warn_session(session, cfg.force)

    # QUELLE construction du paquet la console exécute-t-elle ? On le constate
    # ici, juste après avoir su que retro.exe est là et AVANT le premier
    # téléchargement, pour la raison que la garde de session dit quelques
    # lignes plus haut : un refus qui arrive après dix minutes d'installation
    # est un refus qui arrive trop tard.
    #
    # La décision, elle, est une fonction PURE (ecart_identite) : c'est ce qui
    # la rend vérifiable sans Windows, et c'est là que vit le contrat.
    attendue = identite_roue(Path(cfg.wheelhouse))
    if attendue is None:
        # Absence de référence n'est PAS un écart : refuser ici punirait une
        # console dont le wheelhouse a simplement été nettoyé. Mais se taire
        # ferait croire à une vérification qui n'a pas eu lieu.
        print(f"avertissement : aucune roue de référence dans {cfg.wheelhouse} "
              "(--wheelhouse) : aucun écart d'identité ne peut être constaté "
              "sur ce passage, et la console peut donc exécuter un paquet "
              "périmé sans que rien ne le dise.", file=sys.stderr)
    invitee = identite_invitee(guest)
    if cfg.reinstaller_le_paquet:
        reinstaller_paquet(guest, cfg.wheelhouse, cfg.partage_roues)
        avant, invitee = invitee, identite_invitee(guest)
        # RELUE, jamais supposée : une réinstallation qu'on croit faite est
        # exactement le défaut d'origine de cette dette.
        print(f"paquet réinstallé : {avant or PACKAGE_UNKNOWN} → "
              f"{invitee or PACKAGE_UNKNOWN}")
    refus = ecart_identite(invitee, attendue)
    if refus is not None:
        if cfg.reinstaller_le_paquet:
            print("error: la réinstallation vient d'être faite et l'écart "
                  "PERSISTE : `pip install --upgrade` n'a pas remplacé le "
                  "paquet sur la console. Chercher pourquoi avant de "
                  "réessayer ; une réinstallation qu'on croit faite est "
                  "exactement le défaut que cette garde existe pour attraper.",
                  file=sys.stderr)
        print(f"error: synchronisation REFUSÉE — {refus}", file=sys.stderr)
        return 8
    print(f"paquet retro sur {cfg.guest_label} : {invitee or PACKAGE_UNKNOWN}")

    # 1. L'installation, rejouée AVEC le manifeste du propriétaire : il vit
    # sur le partage, que l'étape 32 ne pouvait pas encore lire.
    print(f"« retro install » sur {cfg.guest_label}...")
    code, rapport = guest.retro(
        ["install", "--emulation-root", cfg.emulation_root,
         "--user-manifest", cfg.user_manifest])
    print(rapport.rstrip())
    status = install_status(code)

    # 2. Le témoin, rafraîchi : il décrit désormais CE passage.
    refresh_witness(guest, temoin, run_courant, status, rapport,
                    cfg.emulation_root, package=invitee or PACKAGE_UNKNOWN)
    print(f"témoin rafraîchi : {STATUS_FILE} → status={status}")

    # 3. La garde. Elle lit ce qui vient d'être écrit, jamais ce qu'on croit
    # avoir écrit : un refus doit venir du fichier que l'invité porte.
    relu = guest.read_text(STATUS_FILE)
    _, cles_relues, _ = parse_witness(relu) if relu else ([], {}, [])
    refus = sync_refusal(cles_relues.get("status"), cles_relues.get("run"),
                         run_courant)
    if refus is not None:
        print(f"error: synchronisation REFUSÉE — {refus}", file=sys.stderr)
        return 4

    # 3 bis. LES BIOS, et cette place-ci exactement. APRÈS l'installation,
    # parce que « retro install » efface le dossier de chaque émulateur à
    # chaque montée de version — les BIOS qui y avaient été portés
    # disparaissent avec lui, et un jeu qui démarrait cesse de démarrer sans
    # que rien ne change du côté de la bibliothèque. AVANT le scan, pour que
    # le rapport décrive une console où ils sont déjà en place.
    #
    # UN ÉCHEC N'ARRÊTE RIEN, et c'est délibéré : un BIOS manquant est un jeu
    # qui ne démarre pas, pas une bibliothèque cassée. Refuser ici retirerait
    # de Steam les vingt jeux qui n'en ont pas besoin. On avertit, et « retro
    # status » nomme ce qui manque.
    print("« retro bios »...")
    code, rapport = guest.retro(
        ["bios", "--bios", cfg.bios,
         "--emulation-root-local", cfg.emulation_root,
         "--user-manifest", cfg.user_manifest,
         "--user-profiles", cfg.user_profiles])
    print(rapport.rstrip())
    if code != 0:
        print("avertissement : tous les BIOS ne sont pas en place (voir "
              "ci-dessus). La synchronisation continue — les jeux qui n'en "
              "ont pas besoin n'ont pas à disparaître de Steam pour autant.",
              file=sys.stderr)

    # 4. L'inventaire. Hors sentinelle : il ne touche pas à Steam, et la
    # fenêtre de retenue doit rester aussi courte que possible.
    print("« retro scan »...")
    code, rapport = guest.retro(
        ["scan", "--roms", cfg.roms, "--roms-windows", cfg.roms,
         "--emulation-root", cfg.emulation_root,
         "--emulation-root-local", cfg.emulation_root,
         "--user-manifest", cfg.user_manifest,
         "--user-profiles", cfg.user_profiles, "--databases", cfg.databases,
         "--output", cfg.inventory])
    print(rapport.rstrip())
    if code != 0:
        print("error: le scan des ROMs a échoué, rien n'a été synchronisé "
              "(Steam n'a même pas été arrêté).", file=sys.stderr)
        return 5

    # 5. La fenêtre : sentinelle, arrêt de Steam, synchronisation. La
    # sentinelle D'ABORD : entre l'arrêt de Steam et l'écriture, une session
    # Moonlight relancerait Steam, qui réécrirait shortcuts.vdf à sa
    # fermeture — la synchronisation serait perdue sans un mot.
    #
    # La pose et le fil sont SOUS le try : un échec au démarrage du fil
    # laisserait sinon une sentinelle sans chemin de retrait, bornée par sa
    # seule expiration.
    keeper = HoldKeeper(guest)
    try:
        place_hold(guest)
        keeper.start()
        # La session a pu commencer pendant l'installation et le scan, qui se
        # comptent en minutes. La sentinelle est déjà posée, donc aucune
        # NOUVELLE session ne verra Steam démarrer ; c'est la session déjà en
        # cours qu'on refuse d'interrompre.
        session = streaming_session(guest)
        refus = session_refusal(session, cfg.force)
        if refus is not None:
            print(f"error: {refus}", file=sys.stderr)
            return 7
        warn_session(session, cfg.force)
        stop_steam(guest)
        args = ["sync", "--steam-root", cfg.steam_root,
                "--steam-root-windows", cfg.steam_root_windows,
                "--emulation-root", cfg.emulation_root,
                "--inventory", cfg.inventory]
        if cfg.steamgriddb_key:
            args += ["--steamgriddb-key", cfg.steamgriddb_key]
        code, rapport = guest.retro(args)
    finally:
        # Quoi qu'il arrive, y compris si la synchronisation a levé : une
        # sentinelle oubliée prive la console de Steam. Son expiration est un
        # filet contre un hôte MORT, pas une excuse pour ne pas la retirer.
        keeper.stop()
        try:
            remove_hold(guest)
        except Exception as exc:  # noqa: BLE001 - ne masque jamais l'échec réel
            print(f"avertissement : la sentinelle {HOLD_FILE} n'a pas pu être "
                  f"retirée ({exc}) ; elle expire d'elle-même dans "
                  f"{HOLD_MAX_AGE_S} s", file=sys.stderr)

    print(rapport.rstrip())
    if code != 0:
        print(f"error: « retro sync » a rendu {code} ; la bibliothèque n'est "
              "pas à jour (le rapport ci-dessus dit pourquoi).", file=sys.stderr)
        return 6
    print("bibliothèque synchronisée ; Steam repartira à la prochaine session "
          "Moonlight (steam-launch.ps1).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Synchronise la bibliothèque rétro de la console")
    ap.add_argument("--guest-ip", default=None,
                    help="adresse de la console (défaut : celle de "
                         "winrm_exec.py, 192.168.3.2)")
    ap.add_argument("--emulation-root", default=EMULATION_ROOT)
    ap.add_argument("--steam-root", default=STEAM_ROOT,
                    help="chemin par lequel la CONSOLE lit shortcuts.vdf ; "
                         "tout tourne dans l'invité, donc identique à "
                         "--steam-root-windows")
    ap.add_argument("--steam-root-windows", default=STEAM_ROOT)
    ap.add_argument("--roms", default=ROMS_ROOT)
    ap.add_argument("--user-profiles", default=USER_PROFILES)
    ap.add_argument("--databases", default=DATABASES,
                    help="bases de données de RetroArch, d'où chaque jeu tire "
                         "son vrai titre ; sans elles les jeux gardent leur "
                         "nom de fichier")
    ap.add_argument("--bios", default=BIOS_ROOT,
                    help="dossier des BIOS sur la console ; « retro bios » y "
                         "télécharge ce qui manque, depuis la source que le "
                         "manifeste du propriétaire déclare")
    ap.add_argument("--user-manifest", default=USER_MANIFEST,
                    help="manifeste du propriétaire, sur le partage ; son "
                         "absence est normale, jamais une erreur")
    ap.add_argument("--inventory", default=INVENTORY)
    ap.add_argument("--retro-exe", default=RETRO_EXE)
    ap.add_argument("--wheelhouse", default=str(WHEELHOUSE),
                    help="la roue que cet hôte a construite et livrée "
                         "(fetch_payload.py --retro) ; c'est la RÉFÉRENCE à "
                         "laquelle la console est opposée. Son absence n'est "
                         "pas un écart : elle est dite, et laisse passer")
    ap.add_argument("--partage-roues", default=str(HOST_WHEELS_SHARE),
                    help="où déposer les roues pour que la console les lise "
                         f"en {GUEST_WHEELS} ; utilisé par "
                         "--reinstaller-le-paquet seulement")
    ap.add_argument("--reinstaller-le-paquet", action="store_true",
                    help="reposer le paquet retro sur la console AVANT tout "
                         "le reste, quand son identité est en écart. Jamais "
                         "automatique : remplacer le paquet est un geste, et "
                         "le faire en passant mettrait une console de salon à "
                         "la merci de l'état de l'arbre de cet hôte")
    ap.add_argument("--force", action="store_true",
                    help="synchroniser MÊME si une session de streaming est "
                         "en cours ; Steam sera arrêté et la partie perdue")
    ap.add_argument("--steamgriddb-key", default=os.environ.get("STEAMGRIDDB_KEY"),
                    help="clé d'API pour l'artwork ; passée à l'invité, donc "
                         "visible dans sa table des processus le temps de la "
                         "synchronisation (défaut : $STEAMGRIDDB_KEY)")
    return ap


def main(argv=None) -> int:
    cfg = build_parser().parse_args(argv)
    cfg.guest_label = cfg.guest_ip or "la console"
    guest = Guest(guest_ip=cfg.guest_ip, retro_exe=cfg.retro_exe)
    return synchronise(guest, cfg)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GuestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
