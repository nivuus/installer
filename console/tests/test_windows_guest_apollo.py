#!/usr/bin/env python3
"""Rendering of the Apollo configuration shipped in the offline payload.

Every key asserted here was verified present in the Apollo 0.4.6 binary on
2026-08-22; a typo in a key name is silently ignored by Apollo, so the test is
the only thing standing between a rendered file and a stream that never gets
HDR. Run: python3 console/tests/test_windows_guest_apollo.py
"""
import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "console" / "guest"))

import apollo  # noqa: E402

failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got!r}, want {want!r}")


def check_raises(label, exc_type, fn):
    try:
        fn()
    except exc_type:
        return
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{label}: raised {type(exc).__name__}, want {exc_type.__name__}")
        return
    failures.append(f"{label}: raised nothing, want {exc_type.__name__}")


# FIX 9 (final review): ApolloParams used to carry ui_username/ui_password/
# state_dir, none of which any renderer read - render_secrets() takes its
# own arguments and never touches the object. Pin that the dead fields stay
# gone, not just that the surviving one (steam_dir) still works.
check_raises("ApolloParams no longer accepts ui_username", TypeError,
             lambda: apollo.ApolloParams(ui_username="nivuus"))

params = apollo.ApolloParams()
conf = apollo.render_conf()
conf_map = {}
for raw in conf.splitlines():
    raw = raw.strip()
    if raw and not raw.startswith("#") and "=" in raw:
        k, _, v = raw.partition("=")
        conf_map[k.strip()] = v.strip()

# Measured 2026-08-22: with ensure_only_display the virtual display was the
# only active path (paths=1), which is what put bpc=10 on the wire.
check("only the virtual display stays active",
      conf_map.get("dd_configuration_option"), "ensure_only_display")
# The isolated option keeps the physical display alive in a corner - wrong for
# a headless box, and the cause of the 2026-07-23 "game on the dummy plug" bug.
check("no isolated corner layout",
      conf_map.get("isolated_virtual_display_option"), "disabled")
check("HDR follows the client", conf_map.get("dd_hdr_option"), "auto")
# The dummy plug is gone: pinning an output name would pin a display that no
# longer exists.
check("no output is pinned", "output_name" in conf_map, False)
# Sans ecran permanent, la sonde d encodeurs du demarrage ne trouve aucun
# peripherique de sortie sur la carte epinglee par adapter_name : les quatre
# encodeurs echouent — le logiciel compris, ce qui prouve que le GPU n y est
# pour rien — et Apollo affiche « Fatal: Unable to find display or encoder
# during startup » en recommandant de ne pas streamer. Fausse alarme, mais une
# fausse alarme marquee « Fatal » apprend a ignorer les vraies.
#
# headless_mode = true fait taire cette banniere, et casse le streaming vers le
# telephone : avec un ecran deja la, Apollo reconfigure un mode existant au lieu
# d'en creer un a la resolution demandee, et le client sort 0,5 s apres s'etre
# connecte (« The surface has been released » dans MediaCodec.configure, puis
# « Video stream start failed: -5 »). Mesure du 2026-08-26/27 : active a
# 22:20:16, premier echec a 22:25:02, le 2410x1080 refonctionne des le retrait.
# Ce test garde la banniere plutot que le bug — le raisonnement complet est dans
# l'en-tete de sunshine.conf.j2.
check("aucun ecran n'est tenu en permanence",
      conf_map.get("headless_mode"), None)
check("credentials are not in sunshine.conf",
      any("p4ssw0rd" in v for v in conf_map.values()), False)

apps = json.loads(apollo.render_apps(params))
# version: 2 ensures Apollo does not migrate from v1 to v2, guaranteeing
# virtual-display is honored (critical for the HDR chain).
check("apps.json declares version 2", apps.get("version"), 2)
names = [a["name"] for a in apps["apps"]]
check("both production apps are declared", sorted(names),
      ["Desktop", "Steam Big Picture"])
desktop = next(a for a in apps["apps"] if a["name"] == "Desktop")
# 🔴 It is the app's virtual-display flag - NOT isolated_virtual_display_option
# - that makes the SudoVDA display appear (trap paid on 2026-07-23).
check("Desktop asks for a virtual display", desktop.get("virtual-display"), True)
# Steam est lance par « detached », JAMAIS par la commande suivie : Apollo tue le
# groupe de processus de la commande suivie a la deconnexion du client, et un
# jeu lance depuis Steam serait dans ce groupe. Detache, Steam survit a la
# deconnexion et la partie continue jusqu a l hibernation sur inactivite.
#
# Et le lancement passe par steam-launch.ps1, qui ATTEND qu Apollo ait pose un
# affichage : hors session la RTX 4070 ne pilote aucun ecran (mesure du
# 2026-08-26 : le bureau vit sur la VGA emulee en 1280x800 a 1 Hz), et le
# Chromium de Steam, qui choisit son moteur de rendu une seule fois au
# demarrage, retomberait sur le rasteriseur logiciel SwiftShader.
for _app in apps["apps"]:
    check(f"{_app['name']} lance Steam par le lanceur temporise",
          all("steam-launch.ps1" in d for d in _app.get("detached", []))
          and len(_app.get("detached", [])) == 1, True)
bp = next(a for a in apps["apps"] if a["name"] == "Steam Big Picture")
check("Big Picture asks for a virtual display", bp.get("virtual-display"), True)

# Chaque application porte une commande SUIVIE : Apollo termine la session quand
# elle rend la main, donc quitter Steam ferme le flux Moonlight. Sans elle — le
# cas jusqu au 2026-08-26, ou les applications ne declaraient que « detached » —
# Apollo n avait aucun processus a surveiller et la session survivait a Steam.
for _app in apps["apps"]:
    check(f"{_app['name']} declare une commande suivie",
          "steam-session.ps1" in _app.get("cmd", ""), True)
check("le mode est passe a la commande suivie",
      [a["cmd"].split("-Mode ")[-1] for a in apps["apps"]],
      ["Desktop", "BigPicture"])
# AUCUN prep-cmd : Apollo attend la fin d un prep-cmd AVANT de lancer
# l application. La maximisation vivait la et ne sortait jamais avant son delai,
# soit 182 s de retard a chaque session (journal Apollo, 2026-08-26 :
# 21:16:04 « Executing Do Cmd » -> 21:19:06 « Spawning steam.exe »).
# Un « do » vide est saute : seul un « do » non vide retarde le lancement.
check("aucune application ne bloque le demarrage avec un prep-cmd",
      any(p.get("do") for a in apps["apps"] for p in a.get("prep-cmd", [])), False)
# Quitter Big Picture ferme le jeu Steam qu on y a ouvert (2026-12-16 : DiRT
# Showdown encore ouvert apres Quitter). Le Bureau ne ferme rien.
_undo = [p.get("undo", "") for p in bp.get("prep-cmd", [])]
check("Big Picture ferme le jeu Steam en cours quand on quitte",
      len(_undo) == 1 and _undo[0].endswith("game-session.ps1 -RunningSteamGame -Close"), True)
check("Big Picture n'eleve pas sa commande de fermeture",
      [p.get("elevated") for p in bp.get("prep-cmd", [])], [False])
desk = next(a for a in apps["apps"] if a["name"] == "Desktop")
check("le Bureau ne ferme aucun jeu", "prep-cmd" in desk, False)

# Sans -WindowStyle Hidden, la commande suivie — qui vit toute la session —
# laisse une fenetre de console PowerShell posee sur le bureau du client. Sur
# une machine dont on a retire explorer.exe precisement pour qu'il ne reste
# rien a l'ecran, ce serait le seul element d'interface Windows visible.
for _app in apps["apps"]:
    _cmds = ([_app["cmd"]] + list(_app.get("detached", []))
             + [p["undo"] for p in _app.get("prep-cmd", []) if p.get("undo")])
    check(f"{_app['name']} n ouvre aucune fenetre de console",
          all("-WindowStyle Hidden" in c for c in _cmds), True)

secrets = apollo.render_secrets("adminpass", "nivuus", "p4ssw0rd")
check("secrets file is a PowerShell data file", secrets.lstrip().startswith("@{"), True)
for needle in ["adminpass", "nivuus", "p4ssw0rd"]:
    check(f"secrets carry {needle}", needle in secrets, True)
# A quote in a secret would break the .psd1 and, worse, could inject.
check_raises("a quote in a secret is refused", apollo.ApolloError,
             lambda: apollo.render_secrets("ad'min", "nivuus", "p4ssw0rd"))
check_raises("an empty UI password is refused", apollo.ApolloError,
             lambda: apollo.render_secrets("adminpass", "nivuus", ""))
# Non-ASCII in a secret would be misdecoded by Windows PowerShell 5.1's ANSI
# codepage, silently corrupting the password.
check_raises("non-ASCII in a secret is refused", apollo.ApolloError,
             lambda: apollo.render_secrets("adminpäss", "nivuus", "p4ssw0rd"))
# ApolloPassword crosses a Start-Process -ArgumentList boundary on the guest
# (Windows PowerShell 5.1 does not quote array elements containing a space),
# so a space or double quote there must be refused, not just single quotes.
check_raises("a space in ApolloPassword is refused", apollo.ApolloError,
             lambda: apollo.render_secrets("adminpass", "nivuus", "p4ss w0rd"))
check_raises("a double quote in ApolloPassword is refused", apollo.ApolloError,
             lambda: apollo.render_secrets("adminpass", "nivuus", 'p4ss"w0rd'))
# AdminPassword never reaches a command line (XML answer file, Set-ItemProperty)
# so it is deliberately NOT restricted the same way - pin the asymmetry.
admin_with_space = apollo.render_secrets("admin pass", "nivuus", "p4ssw0rd")
check("a space in AdminPassword is still accepted",
      "admin pass" in admin_with_space, True)

# Apollo 0.4.6 en version 2 EXIGE un uuid par application : sans lui il rejette
# chaque entree avec [json.exception.out_of_range.403] key 'uuid' not found, ne
# charge AUCUNE appli, et fabrique une entree « Desktop (fallback) » sans
# virtual-display — l appliance streame alors la VGA emulee en x264 logiciel.
# Mesure sur l invite le 2026-08-25.
import json as _json  # noqa: E402 - deliberately here, under the measurement it belongs to
_apps = _json.loads(apollo.render_apps(apollo.ApolloParams()))
check("apps.json declare la version 2", _apps.get("version"), 2)
check("aucune cle racine inconnue (forme validee sur le binaire reel)",
      sorted(_apps.keys()), ["apps", "env", "version"])
check("chaque application porte un uuid",
      all(a.get("uuid") for a in _apps["apps"]), True)
# Un client Moonlight identifie ses raccourcis par uuid : les changer casserait
# les raccourcis de tous les clients appaires. Ils sont donc figes ici.
check("les uuid sont stables",
      [a["uuid"] for a in _apps["apps"]],
      ["59a5f434-e7d4-5124-b98c-eef9441c650c",
       "26d810f3-c03b-5cb9-a30c-3f4b153db202"])

# Sans sunshine_name, Apollo annonce le nom NetBIOS (NIVUUS-WIN) et c'est lui
# que les clients Moonlight affichent. Verifie sur l'invite : /serverinfo rend
# <hostname>Nivuus</hostname>.
_conf = apollo.render_conf()
check("sunshine.conf nomme l hote pour les clients",
      any(ligne.strip() == "sunshine_name = Nivuus"
          for ligne in _conf.splitlines()), True)

# Two-pass NVENC timed out on every frame while a game saturated the GPU
# (2026-11-08): the stream froze black every few seconds. See the template.
check("sunshine.conf runs NVENC in a single pass",
      any(line.strip() == "nvenc_twopass = disabled"
          for line in _conf.splitlines()), True)

# min_log_level est la SEULE chose qui rende la dette C1 observable. Aucune
# manette ne vibre nulle part, et le maillon qui appartient a ce depot -
# Apollo qui renvoie le rumble au client - ne se mesure que dans sunshine.log.
# Un niveau abaisse a warning ne casserait rien de visible: le flux marcherait
# toujours, et la seule chose perdue serait la capacite de savoir POURQUOI la
# manette est muette. C'est exactement le genre de reglage qu'on abaisse « pour
# alleger le journal » six mois plus tard, sans voir ce qu'on eteint.
#
# Le test epingle donc les deux moities: la valeur, et la phrase qui dit
# pourquoi elle est la. Un gabarit dont chaque autre cle porte son
# raisonnement, et dont celle-ci n'en portait aucun, se relit comme un
# reliquat de mise au point.
_lignes = _conf.splitlines()
_idx = [i for i, ligne in enumerate(_lignes)
        if ligne.strip().startswith("min_log_level")]
check("sunshine.conf pose un seul min_log_level", len(_idx), 1)
if _idx:
    check("le journal Apollo est au niveau info",
          _lignes[_idx[0]].strip(), "min_log_level = info")
    # Le bloc de commentaire qui precede immediatement la cle.
    _j = _idx[0] - 1
    _bloc = []
    while _j >= 0 and (_lignes[_j].startswith("#") or not _lignes[_j].strip()):
        if not _lignes[_j].strip() and _bloc:
            break
        if _lignes[_j].startswith("#"):
            _bloc.append(_lignes[_j])
        _j -= 1
    _bloc = "\n".join(reversed(_bloc)).lower()
    check("le gabarit dit a quoi ce niveau sert", "rumble" in _bloc, True)
    check("et renvoie a la dette qui en depend", "c1" in _bloc, True)

# render_retro() must ALWAYS produce a file, in both cases: an absent
# config/retro.psd1 must never be how "retro is off" is expressed (see
# apollo.render_retro's docstring and payload.verify_staged's required list).
_retro_off = apollo.render_retro(False)
check("retro off is a PowerShell data file",
      _retro_off.lstrip().startswith("@{"), True)
check("retro off is explicit, not absent",
      "Enabled = $false" in _retro_off, True)
check("retro off does not also claim enabled",
      "Enabled = $true" in _retro_off, False)

_retro_on = apollo.render_retro(True)
check("retro on flips the flag", "Enabled = $true" in _retro_on, True)
check("retro on does not also claim disabled",
      "Enabled = $false" in _retro_on, False)

if failures:
    print(f"FAIL ({len(failures)})")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK")

# LE TYPE DE MANETTE VIRTUELLE. Sans cette cle, Apollo vaut « auto » et
# choisit le type A CHAQUE CONNEXION (alloc_gamepad, src/platform/windows/
# input.cpp v0.4.6) : quatre manettes differentes branchees ensemble donnent
# quatre peripheriques de types melanges, et aucun emulateur ne peut nommer
# ses quatre ports de facon stable la-dessus. Mesure du 2026-08-30 : le type
# avait deja bascule tout seul de Xbox 360 a DualShock 4 entre deux sessions,
# sans un mot.
#
# Le test epingle la VALEUR et le fait qu'elle soit unique. « auto » est le
# defaut d'Apollo : une cle retiree ne laisserait aucun symptome visible tant
# qu'un seul joueur joue avec toujours la meme manette, et les quatre ports
# deviendraient imprevisibles le jour ou quelqu'un en branche une seconde.
_idx = [i for i, ligne in enumerate(_lignes)
        if ligne.strip().startswith("gamepad =")]
check("sunshine.conf pose un seul type de manette", len(_idx), 1)
if _idx:
    check("le type de manette virtuelle est epingle a x360",
          _lignes[_idx[0]].strip(), "gamepad = x360")
