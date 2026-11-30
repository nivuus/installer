# policy: allow-fr-file - ruled 2026-09-05 for retro_sync.py, reason below.
# Its comments and docstrings were moved here, unchanged, when retro_sync.py
# was split (docs/console-dettes.md, CI-1). Moving a line is not translating
# it: the translation stays tracked under CI-3, with the rest of the file.

"""Which build of the retro package the console runs, and the remedy.

The wheel the host shipped, what the console answers to `retro identite`, the
pure decision between the two (ecart_identite), and --reinstaller-le-paquet's
reinstall over the Console share. retro_sync.py re-exports every name.
"""
from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

from retro_sync_guest import PIP_TIMEOUT_S, GuestError, _ps_quote

# --- L'identité du paquet retro. ------------------------------------------
#
# Deux roues peuvent porter le même « 0.1.0 » sans contenir le même code, et
# `pip install --no-index --find-links ... --upgrade retro` ne réinstalle alors
# RIEN (mesure du 2026-08-29 : « Requirement already satisfied »). Un correctif
# écrit, testé et commité dans `packages/retro` pouvait donc rester sans le
# moindre effet sur la console, et l'erreur obtenue décrivait le symptôme
# d'origine — exactement comme si le correctif était faux. Le paquet porte
# désormais une version qui BOUGE, gravée à la construction ; ce qui suit est
# ce qui la CONSTATE, côté hôte.
#
# console/guest_steps.py::DEFAULT_GUEST_WORKDIR + fetch_payload.py :
# drivers_dir = <workdir>/payload, puis retro/wheels.
WHEELHOUSE = Path("/var/lib/nivuus/guest/payload/retro/wheels")
# Le partage « Console » (domain.py::SHARES), que 35-shares.ps1 monte en G:.
# C'est le SEUL canal capable de porter une roue : Guest.write_text encode tout
# en base64 DANS une ligne de commande bornée à 32 767 caractères.
HOST_WHEELS_SHARE = Path("/media/data/Console/retro/wheels")
GUEST_WHEELS = r"G:\retro\wheels"
# 32-retro.ps1 ($PythonRoot) : c'est ce python-là qui porte le paquet.
PYTHON_EXE = r"C:\Python\python.exe"
# retro-status.ps1 / 32-retro.ps1 ($RetroPackage) : ce que le témoin porte
# quand personne n'a su dire quelle construction tourne.
PACKAGE_UNKNOWN = "inconnue"


def identite_roue(wheelhouse: Path) -> str | None:
    """La version de la roue que l'hôte a livrée, ou None s'il n'en a aucune.

    Lue dans la METADATA de la roue, pas dans son nom de fichier : le nom
    échappe le « + » du segment local en « _ », et reconstituer une version à
    l'envers est le genre de devinette qui se trompe en silence.
    """
    try:
        roues = sorted(Path(wheelhouse).glob("retro-*.whl"))
    except OSError:
        return None
    if len(roues) != 1:
        return None          # zéro : pas de référence. Plusieurs : ambiguïté.
    with zipfile.ZipFile(roues[0]) as z:
        nom = next((n for n in z.namelist()
                    if n.endswith(".dist-info/METADATA")), None)
        if nom is None:
            return None
        for ligne in z.read(nom).decode("utf-8", "replace").splitlines():
            if ligne.startswith("Version: "):
                return ligne.split(": ", 1)[1].strip()
    return None


def identite_invitee(guest) -> str | None:
    """Ce que la console dit exécuter, ou None si elle ne sait pas le dire.

    Un code non nul n'est PAS une panne à remonter : sur un paquet antérieur à
    D6 la sous-commande n'existe pas, argparse rend 2, et c'est justement le
    constat qu'on cherche.
    """
    code, rapport = guest.retro(["identite"])
    if code != 0:
        return None
    lignes = [ligne.strip() for ligne in rapport.splitlines() if ligne.strip()]
    return lignes[0] if lignes else None


def ecart_identite(invitee: str | None, attendue: str | None) -> str | None:
    """Le motif de refus, ou None quand il n'y a rien à reprocher.

    Même forme que sync_refusal, et pour la même raison : la décision est une
    fonction PURE, donc vérifiable sans Windows, et c'est là que vit le
    contrat. Elle REFUSE au lieu de signaler — D6 existe précisément parce que
    rien n'a arrêté personne, et un message ignorable reproduirait le défaut
    d'un cran. Le remède tient en une option (--reinstaller-le-paquet), ce qui
    est la condition pour que refuser reste tenable.
    """
    if attendue is None:
        return None          # pas de référence : ce n'est pas un écart.
    if invitee is None:
        return ("la console ne sait pas dire quelle construction du paquet "
                "elle exécute (« retro identite » n'y existe pas) : son paquet "
                f"est ANTÉRIEUR à celui que cet hôte a livré ({attendue}). "
                "Tout ce qu'un correctif récent a changé y est absent, et le "
                "scan produirait un inventaire par du code périmé. Réinstaller "
                "le paquet : relancer ce script avec --reinstaller-le-paquet.")
    if invitee != attendue:
        return (f"la console exécute le paquet {invitee} alors que cet hôte a "
                f"livré {attendue} : ce n'est pas le même code. Un inventaire "
                "produit là-bas ne décrit pas ce que ce dépôt contient, et "
                "l'écart ne se verrait nulle part ailleurs — les deux roues "
                "peuvent porter le même 0.1.0. Réinstaller le paquet : "
                "relancer ce script avec --reinstaller-le-paquet.")
    return None


def copier_roues(wheelhouse: Path, partage: Path) -> list[str]:
    """Repose le wheelhouse de l'hôte sur le partage que la console lit.

    TOUTES les roues, pas seulement celle de `retro` : `pip install
    --no-index` exige la fermeture complète des dépendances sur place, et le
    provisionnement ne doit pas dépendre de PyPI.

    C'est le partage, jamais WinRM : `Guest.write_text` encode tout en base64
    DANS une ligne de commande bornée à 32 767 caractères, et une roue pèse
    cent fois cela.
    """
    roues = sorted(Path(wheelhouse).glob("*.whl"))
    if not roues:
        raise GuestError(
            f"aucune roue dans {wheelhouse} : il n'y a rien à réinstaller. "
            "Reconstruire la charge utile (fetch_payload.py --retro), ou "
            "nommer le bon dossier avec --wheelhouse.")
    partage = Path(partage)
    partage.mkdir(parents=True, exist_ok=True)
    for roue in roues:
        shutil.copy2(roue, partage / roue.name)
    return [roue.name for roue in roues]


def reinstaller_paquet(guest, wheelhouse, partage,
                       python_exe: str = PYTHON_EXE,
                       wheels_invite: str = GUEST_WHEELS) -> None:
    """Repose le paquet retro sur la console, hors ligne, par le partage.

    Sans ce remède, refuser serait cruel : la console deviendrait non
    synchronisable sans geste de sortie, et la seule façon de remettre le
    paquet à jour serait de reconstruire la charge utile, l'ISO de réponses,
    et de reprovisionner — pour remplacer cent kilo-octets de Python.

    Ce qui rend ce remède possible et ne l'était pas : une version qui BOUGE.
    Avec deux roues numérotées 0.1.0, le `pip install --upgrade` ci-dessous
    est un no-op mesuré (« Requirement already satisfied »).
    """
    noms = copier_roues(Path(wheelhouse), Path(partage))
    print(f"{len(noms)} roue(s) copiée(s) de {wheelhouse} vers {partage}, "
          f"que la console lit en {wheels_invite}")
    code, rapport = guest.execute(
        f"{_ps_quote(python_exe)} -m pip install --no-index --find-links "
        f"{_ps_quote(wheels_invite)} --upgrade retro",
        "pip install retro", timeout=PIP_TIMEOUT_S)
    print(rapport.rstrip())
    if code != 0:
        raise GuestError(
            f"`pip install` a rendu {code} dans l'invité : le paquet n'a pas "
            "été remplacé (le rapport ci-dessus dit pourquoi). Rien d'autre "
            "n'a été fait.")


