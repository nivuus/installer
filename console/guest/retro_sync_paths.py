# policy: allow-fr-file - ruled 2026-09-05 for retro_sync.py, reason below.
# Its comments and docstrings were moved here, unchanged, when retro_sync.py
# was split (docs/console-dettes.md, CI-1). Moving a line is not translating
# it: the translation stays tracked under CI-3, with the rest of the file.

"""What the guest carries, as retro_sync.py and its modules name it.

Data only, and the leaf of the retro_sync modules: every one of them may
import it, it imports none of them. Most values are also written in
PowerShell elsewhere in this package, and test_windows_guest_retro_sync.py
pins those against THAT file. retro_sync.py re-exports every name.
"""
from __future__ import annotations

# --- Ce que l'invité porte. Ces valeurs sont écrites en PowerShell ailleurs
# dans ce dépôt ; le test les épingle contre CES fichiers-là plutôt que de les
# recopier, pour qu'un renommage d'un côté ne survive pas au silence de l'autre
# (le pont retro.psd1 s'était rompu exactement comme ça).
# provision/assets/retro-status.ps1
STATUS_FILE = r"D:\state\retro.status"
RUN_FILE = r"C:\nivuus\state\provision.started"
RUN_UNKNOWN = "hors-run-all"
# provision/assets/steam-launch.ps1
HOLD_FILE = r"C:\nivuus\state\steam.hold"
HOLD_MAX_AGE_S = 300
# 32-retro.ps1
EMULATION_ROOT = r"D:\Emulation"
RETRO_EXE = r"C:\Python\Scripts\retro.exe"

# steam-launch.ps1 ($SteamExe). Épinglé par le test contre CE fichier-là, et
# pas seulement par correction : si les deux chemins divergent, le `Test-Path`
# de l'arrêt échoue, `-shutdown` n'est jamais envoyé — mais la terminaison
# forcée, elle, tue Steam quand même. L'arrêt propre dégénérerait en kill dur
# EN SILENCE, et le shortcuts.vdf que Steam s'apprêtait à écrire serait perdu.
STEAM_ROOT = r"D:\Steam"
STEAM_EXE = r"D:\Steam\steam.exe"
# templates/apps.json.j2 : la commande qu'Apollo SUIT pendant toute la session
# de streaming. Elle vit exactement aussi longtemps que la session, ce qui en
# fait le seul marqueur fiable depuis l'hôte — Apollo, lui, tourne en service
# et serait présent session ou pas.
SESSION_SCRIPT = "steam-session.ps1"
# MESURÉ le 2026-08-29, en jouant la tâche 6 du plan D6 : la bibliothèque
# vit dans G:\Games (Atari\, Nintendo\, Sony\), et G:\ROMs N'EXISTE PAS.
# `retro scan` échouait donc sur « racine des ROMs introuvable » à chaque
# passage aux valeurs par défaut — depuis que cette constante existe, un seul
# commit l'ayant jamais touchée. Le partage G: est /media/data/Console côté
# hôte, ce que la copie des roues de --reinstaller-le-paquet a confirmé au
# même passage. Le plan de D8 dit la même chose de son côté : il range les
# jeux PS4 dans G:\Games\Sony\PS4 « pour que ce qui s'y installera tombe là
# où retro scan regarde ».
ROMS_ROOT = r"G:\Games"
USER_MANIFEST = r"G:\retro\emulators.toml"
# MESURÉ le 2026-08-29 : `scan` recevait le manifeste du propriétaire mais PAS
# ses profils. Or déclarer un émulateur au manifeste ne suffit pas à s'en
# servir — il lui faut un profil, qui dit quels dossiers lui appartiennent.
# Sans ce dossier, « Nintendo\Switch » est un système INCONNU, et la
# synchronisation a retiré de Steam les six jeux qu'il servait, en silence et
# en purgeant leur artwork. L'asymétrie est exactement celle que le plan du
# sous-projet D de `retro` annonce. L'absence du dossier est normale et n'est
# jamais une erreur : il vit sur un partage qui peut ne pas être monté.
USER_PROFILES = r"G:\retro\profiles"
# Le dossier où le propriétaire dépose ses BIOS, et où « retro bios » les
# télécharge. Sur le partage, comme le manifeste : il survit à une
# reconstruction de la machine virtuelle, ce que D:\Emulation ne fait pas.
BIOS_ROOT = r"G:\retro\bios"
# Les bases de données que RetroArch livre DANS son archive. Elles donnent à
# chaque jeu son vrai titre — « mslug2 » devient « Metal Slug 2 », que
# SteamGridDB sait illustrer, alors qu'un nom de romset ne trouve rien. Le
# chemin suit l'installation de RetroArch : « retro install » l'efface à
# chaque montée de version et la réextrait, bases comprises.
DATABASES = r"D:\Emulation\RetroArch\RetroArch-Win64\database\rdb"
INVENTORY = r"C:\nivuus\state\retro-inventory.json"
