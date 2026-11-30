# policy: allow-fr-file - ruled 2026-09-05 for retro_sync.py, reason below.
# Its comments and docstrings were moved here, unchanged, when retro_sync.py
# was split (docs/console-dettes.md, CI-1). Moving a line is not translating
# it: the translation stays tracked under CI-3, with the rest of the file.

"""The durable witness D:\\state\\retro.status: read it, judge it, rewrite it.

Everything here but read_run_id() and refresh_witness() is pure, so the
contract can be checked without Windows. retro_sync.py re-exports every name.
"""
from __future__ import annotations

import datetime

from retro_sync_identity import PACKAGE_UNKNOWN
from retro_sync_paths import RUN_FILE, RUN_UNKNOWN, STATUS_FILE, USER_MANIFEST

STATUS_OK = "ok"
STATUS_DISABLED = "disabled"
STATUS_PARTIAL = "partial"
STATUS_MANIFEST_UNREADABLE = "manifest-unreadable"

# Le témoin est lu par un humain, dans six mois, sur une console sans clavier :
# il porte le rapport, pas un journal. Au-delà, la queue est ce qui compte (le
# rapport d'installation nomme ses échecs à la fin).
#
# LA BORNE EN CARACTÈRES N'EST PAS COSMÉTIQUE. Le témoin voyage vers l'invité
# DANS une ligne de commande : pywinrm encode le script PowerShell en UTF-16LE
# puis en base64, et le passe à `powershell -encodedcommand`. Windows refuse
# une ligne de commande de plus de 32767 caractères, et l'encodage multiplie la
# taille par ~2,7. Un rapport bavard ferait donc échouer l'écriture du témoin —
# c'est-à-dire précisément l'écriture qui doit survivre à l'incident.
MAX_REPORT_LINES = 200
MAX_REPORT_CHARS = 4000


# --------------------------------------------------------------------------
# Le témoin : lecture, décision, réécriture. Tout ce qui suit est pur, donc
# vérifiable sans Windows — et c'est là que vit le contrat.
# --------------------------------------------------------------------------

def parse_witness(text: str):
    """(en-tête, clés, rapport) d'un témoin.

    L'en-tête est le contrat que retro-status.ps1 inscrit en tête du fichier
    produit. On le REPREND tel quel quand on réécrit le témoin, plutôt que
    d'en recopier une version ici : deux textes indépendants divergent, et
    c'est le lecteur du témoin qui paye la divergence.
    """
    header, cles, rapport = [], {}, []
    phase = "header"
    for ligne in text.splitlines():
        if phase == "header":
            if not ligne.strip() or ligne.startswith("#"):
                header.append(ligne)
                continue
            phase = "cles"
        if phase == "cles":
            if ligne.strip() == "report:":
                phase = "report"
                continue
            cle, sep, valeur = ligne.partition("=")
            if sep:
                cles[cle.strip()] = valeur.strip()
            continue
        rapport.append(ligne)
    return header, cles, rapport


def install_status(exit_code: int) -> str:
    """Le status que MÉRITE un `retro install`, selon son code de sortie.

    Même lecture que 32-retro.ps1, qui écrit le témoin la première fois : 0
    tout est installé, 1 au moins un émulateur manque et le rapport nomme
    lesquels, le reste le manifeste n'a pas pu être lu.
    """
    if exit_code == 0:
        return STATUS_OK
    if exit_code == 1:
        return STATUS_PARTIAL
    return STATUS_MANIFEST_UNREADABLE


def sync_refusal(status: str | None, run: str | None, run_courant: str) -> str | None:
    """Le motif de refus de synchroniser, ou None quand c'est autorisé.

    Fermé par défaut : tout ce qui n'est pas un « ok » du passage courant est
    un refus, y compris un status inconnu — un témoin qu'on ne sait pas lire
    ne prouve rien, et une bibliothèque d'entrées mortes est pire qu'une
    bibliothèque absente.
    """
    if status is None:
        return (f"aucun témoin sur {STATUS_FILE} : l'étape 32 du "
                "provisionnement n'a jamais écrit sur ce volume. Rien ne dit "
                "que les émulateurs sont installés, et synchroniser sans le "
                "savoir peuple Steam d'entrées qui ne démarrent pas. Vérifier "
                r"C:\nivuus\provision.log et D:\state\PROVISION.failed.")
    # DÉFENSE EN PROFONDEUR, et rien de plus dans la séquence de ce script :
    # le rafraîchissement écrit toujours le passage COURANT juste avant que
    # cette garde ne relise le fichier, donc ce cas n'y survient pas. Il
    # existe pour l'appelant qui lirait un témoin sans l'avoir rafraîchi, et
    # pour que la règle du contrat vive dans la fonction qui juge.
    if run is not None and run != run_courant:
        return (f"le témoin porte run={run} alors que le passage de "
                f"provisionnement courant est {run_courant} : il décrit une "
                "installation ANTÉRIEURE, conservée par le volume persistant. "
                "Son status ne dit rien de ce qui vient de se passer. Rejouer "
                "le provisionnement, ou relancer ce script (qui rejoue "
                "« retro install » et rafraîchit le témoin).")
    if status == STATUS_OK:
        return None
    if status == STATUS_DISABLED:
        return ("le témoin dit « disabled » : le rétrogaming n'a pas été "
                "demandé sur cette console, il n'y a rien à synchroniser. "
                "Cocher l'option et reconstruire la machine virtuelle pour "
                "l'activer.")
    if status == STATUS_PARTIAL:
        return ("le témoin dit « partial » : au moins un émulateur n'est pas "
                "installé, et le rapport du témoin nomme lesquels. `retro "
                "scan` fabriquerait quand même leurs chemins sans vérifier "
                "qu'ils existent : la bibliothèque Steam se peuplerait "
                "d'entrées qui ne démarrent pas. Lever la cause (URL morte, "
                "réseau) puis relancer ce script, qui rejoue l'installation.")
    if status == STATUS_MANIFEST_UNREADABLE:
        return ("le témoin dit « manifest-unreadable » : le manifeste n'a pas "
                "pu être lu et AUCUN émulateur n'est installé. Corriger "
                f"{USER_MANIFEST} (le rapport du témoin dit ce qui cloche) "
                "puis relancer ce script.")
    if status in ("started", "interrupted"):
        return (f"le témoin dit « {status} » : l'étape 32 n'a pas abouti, "
                "l'installation des émulateurs est incomplète ou nulle. Le "
                "rapport du témoin porte la cause (error=). Lever la cause "
                "puis relancer ce script.")
    return (f"le témoin porte un status inconnu de ce script : « {status} ». "
            "Refus par précaution : la liste des status autorisés est en tête "
            f"de {STATUS_FILE}, et seul « ok » autorise la synchronisation.")


# Une seule ligne d'en-tête ajoutée par l'hôte, parce que le contrat que le
# témoin porte dit « écrit par 32-retro.ps1 » et que ce n'est plus vrai après
# ce passage. Elle est ajoutée une fois, jamais empilée à chaque exécution.
HOST_NOTE = ("# Ce temoin a ete RAFRAICHI depuis l hote par retro_sync.py, "
             "apres avoir rejoue « retro install » : le status ci-dessous "
             "decrit ce passage-la.")


def format_witness(header, run: str, status: str, emulation_root: str,
                   rapport, when: str | None = None,
                   package: str = PACKAGE_UNKNOWN) -> str:
    """Le témoin, dans la forme EXACTE que Write-RetroStatus produit.

    Même ordre de clés, mêmes fins de ligne, même absence de BOM : le fichier
    doit rester lisible par quiconque connaît l'un des deux écrivains.

    `package` replie sur « inconnue », comme Write-RetroStatus : c'est ce que
    porte un témoin écrit avant que la console ait su répondre, et le prétendre
    autrement serait un mensonge daté.
    """
    if when is None:
        when = datetime.datetime.now().astimezone().isoformat()
    lignes = list(header)
    if HOST_NOTE not in lignes:
        lignes.append(HOST_NOTE)
    lignes += [f"run={run}", f"status={status}", f"when={when}",
               f"emulation_root={emulation_root}", f"package={package}",
               "report:"]
    lignes += list(rapport)
    return "\r\n".join(lignes) + "\r\n"


def cap_report(text: str):
    """La queue du rapport, bornée en lignes ET en caractères.

    La queue, jamais la tête : c'est la fin d'un rapport d'installation qui
    nomme ce qui a échoué.
    """
    lignes = text.splitlines()
    coupe = max(0, len(lignes) - MAX_REPORT_LINES)
    lignes = lignes[coupe:]
    while lignes and sum(len(ln) + 2 for ln in lignes) > MAX_REPORT_CHARS:
        lignes.pop(0)
        coupe += 1
    if coupe:
        return [f"[... {coupe} ligne(s) omise(s) par retro_sync.py ...]"] + lignes
    return lignes


def read_run_id(guest) -> str:
    """L'identifiant du passage de provisionnement courant.

    Même repli que retro-status.ps1 quand run-all.ps1 n'a rien laissé : les
    deux côtés doivent nommer l'absence de la même façon, sinon la
    comparaison échoue là où elle devrait passer.
    """
    contenu = guest.read_text(RUN_FILE)
    return RUN_UNKNOWN if contenu is None else contenu.strip()


def refresh_witness(guest, ancien: str | None, run: str, status: str,
                    rapport: str, emulation_root: str,
                    package: str = PACKAGE_UNKNOWN) -> None:
    """Réécrit le témoin avec le résultat du `retro install` qu'on vient de
    rejouer. Sans ça, un « partial » survivrait à sa propre réparation.

    `package` est ce que la console a répondu à `retro identite` sur CE
    passage : le témoin doit dire quelle construction du paquet a produit le
    status qu'il porte, sinon il décrit un résultat sans dire par quel code."""
    header, _, _ = parse_witness(ancien) if ancien else ([], {}, [])
    if not header:
        header = ["# Temoin de l etape 32 (retrogaming). Le contrat complet "
                  "(les six status, et lequel autorise la synchronisation) est "
                  "dans provision/assets/retro-status.ps1, qui l inscrit "
                  "normalement ici meme."]
    guest.write_text(STATUS_FILE, format_witness(
        header, run, status, emulation_root, cap_report(rapport),
        package=package))
