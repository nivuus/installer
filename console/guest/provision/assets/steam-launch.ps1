<#
    Demarre Steam, mais SEULEMENT une fois qu Apollo a pose un vrai affichage.

    C est l entree « detached » des deux applications d apps.json. Detache, donc
    hors du groupe de processus qu Apollo tue a la fin d une session : un jeu
    lance depuis ce Steam survit a une deconnexion du client.

    L ATTENTE EST LA RAISON D ETRE DE CE SCRIPT. L interface de Steam est du
    Chromium (CEF), et CEF choisit son moteur de rendu UNE FOIS, au demarrage,
    parmi les adaptateurs qui pilotent un affichage. Or hors session cette
    machine n en a aucun sur la RTX 4070 — mesure du 2026-08-26, invite au
    repos :
        NVIDIA GeForce RTX 4070             VideoModeDescription vide
        Microsoft Basic Display Adapter     1280 x 800 a 1 Hz   <- le bureau
        SudoMaker Virtual Display Adapter   800 x 600
    Un Steam demarre dans cet etat retombe sur SwiftShader, un rasteriseur
    LOGICIEL, pour toute la duree du processus (webhelper_gpu.txt :
    gpu_compositing = disabled_software). La petite fenetre du bureau y survit ;
    Big Picture, qui repeint 5120x1440 en entier, non — d ou « ca ne laggue
    qu en Big Picture ».

    Le journal existe pour que la prochaine session tranche sans avoir a
    deviner : il enregistre ce que le script a observe et par quelle condition
    il est sorti.

    STEAM.HOLD : la synchronisation de bibliotheque (hote) arrete Steam pour
    reecrire shortcuts.vdf, que Steam re-ecrit lui-meme a sa fermeture. C est
    ce script qui remet Steam en route des qu une session Moonlight redemarre
    - et donc lui, plus que le shell de session (qui ne lance plus Steam
    depuis le 2026-08-26), qui pouvait ecraser une synchronisation en cours en
    relancant Steam pendant qu elle ecrit. Un sentinel pose par l hote fait
    sauter le lancement ; son age vient de l horodatage du FICHIER, pas d une
    variable de ce processus qui ne survit pas d un appel a l autre, afin de
    rester correct meme si l hote qui l a pose disparait en route.

    LE CONTROLE EST REPETE A CHAQUE POINT DE LANCEMENT, PAS UNE SEULE FOIS EN
    HAUT DE SCRIPT. La sequence hote est : poser le sentinel, PUIS arreter
    Steam, PUIS synchroniser. Un controle unique fait tout en haut laisserait
    une fenetre allant jusqu a $WaitSeconds (45 s, l attente d affichage) ou
    le sentinel peut apparaitre APRES que ce script l a deja verifie absent -
    Steam demarrerait alors en plein milieu de l ecriture, exactement l echec
    intermittent que ce fichier existe pour supprimer. D ou Test-SteamHold,
    revalidee juste avant chacun des trois lancements possibles (l attente
    elle-meme, le steam:// envoye a un Steam deja vivant, et le Start-Process
    final).
#>
# Mode Game: one game's Apollo entry (apollo_library.py). Same wait for the
# display, then $Uri (steam://rungameid/<id>) is handed to steam.exe - to the
# running instance, or as the command line of a cold start, which is exactly
# what Steam's own protocol handler does (steam.exe -- "%1").
# BIG PICTURE IS OPENED UNDER THE GAME, on both paths. Without it a cold start
# brings up the desktop client, so the stream shows the Windows desktop and
# the desktop Steam window whenever the game is not in front - the owner saw
# "back to the desktop" three times in one Spyro session (2026-12-14).
# Measured that day on the guest: `steam.exe -bigpicture -- steam://rungameid/
# 996580` logs "forcing gamepadui via -bigpicture", then runs the URI, and the
# game opens over "Steam Big Picture Mode". Quitting the game still ends the
# session (game-session.ps1).
param([ValidateSet('Desktop', 'BigPicture', 'Game')][string]$Mode = 'Desktop',
      [string]$Uri = '')

$ErrorActionPreference = 'Continue'
$SteamExe = 'D:\Steam\steam.exe'
$Log = 'C:\nivuus\apollo\steam-launch.log'
$HoldFile = 'C:\nivuus\state\steam.hold'
# Une synchronisation qui plante ne doit pas priver la console de Steam
# indefiniment sans que personne ne le remarque - cette machine n a ni clavier
# ni ecran physique. Passe ce delai le sentinel est ignore, hote present ou pas.
$HoldMaxAgeSeconds = 300

# Borne haute VOLONTAIREMENT COURTE. Attendre protege le rendu ; attendre trop
# reproduit le defaut qu on vient de corriger, ou un prep-cmd retardait chaque
# session de 182 secondes. Passe ce delai on lance quand meme : un Steam en
# rendu logiciel vaut mieux qu un ecran vide.
$WaitSeconds = 45

function Get-Adapters {
    Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue |
        Select-Object Name, VideoModeDescription, CurrentRefreshRate
}

function Write-Log([string]$Message) {
    try { Add-Content -Path $Log -Value ("{0}  {1}" -f (Get-Date -Format 's'), $Message) } catch { }
}

# Get-Item SEUL, jamais Test-Path puis Get-Item : entre les deux, l hote a le
# temps de retirer le sentinel, et lire son horodatage sur un fichier qui
# vient de disparaitre lancerait une erreur (ou, silencieuse, une duree bidon).
# Get-Item -ErrorAction SilentlyContinue rend le meme $null que le fichier soit
# absent ou parti entre-temps : une seule question, une seule reponse.
function Test-SteamHold {
    $item = Get-Item -Path $HoldFile -ErrorAction SilentlyContinue
    if (-not $item) { return $false }
    $age = (Get-Date) - $item.LastWriteTime
    if ($age.TotalSeconds -lt $HoldMaxAgeSeconds) {
        Write-Log ("steam.hold actif depuis {0:N0} s (< {1} s) - bibliotheque en cours de synchronisation, lancement differe" -f $age.TotalSeconds, $HoldMaxAgeSeconds)
        return $true
    }
    Write-Log ("steam.hold perime depuis {0:N0} s (>= {1} s) - ignore" -f $age.TotalSeconds, $HoldMaxAgeSeconds)
    return $false
}

# Steam's language on a new Windows install: see steam-language.ps1, which
# lives next to this script (25-apollo.ps1 and the library sync copy both).
. (Join-Path $PSScriptRoot 'steam-language.ps1')

Write-Log "--- lancement demande, Mode=$Mode"
# Only a steam:// URI is handed on: the entry is generated, but a typo in it
# must not become a command line for steam.exe.
if ($Mode -eq 'Game' -and $Uri -notmatch '^steam://rungameid/\d+$') {
    Write-Log "game URI refused: '$Uri'"
    return
}

if (Test-SteamHold) { return }

# Deux signaux, dont un seul suffit :
#  - un moniteur WMI apparait : SudoVDA a presente un EDID, donc un affichage
#    est reellement attache ;
#  - la VGA emulee perd son mode : c est ce que fait litteralement
#    dd_configuration_option = ensure_only_display, qui desactive tout autre
#    affichage au profit de l ecran virtuel.
$reason = 'delai depasse'
$deadline = (Get-Date).AddSeconds($WaitSeconds)
while ((Get-Date) -lt $deadline) {
    $monitors = @(Get-CimInstance -Namespace root\wmi -ClassName WmiMonitorBasicDisplayParams -ErrorAction SilentlyContinue)
    if ($monitors.Count -gt 0) { $reason = "moniteur attache ($($monitors.Count))"; break }
    $basic = Get-Adapters | Where-Object { $_.Name -like '*Basic Display*' }
    if ($basic -and -not $basic.VideoModeDescription) { $reason = 'VGA emulee desactivee'; break }
    Start-Sleep -Milliseconds 500
}
Write-Log "attente terminee : $reason"
foreach ($a in Get-Adapters) {
    Write-Log ("  adaptateur {0} | mode '{1}' | {2} Hz" -f $a.Name, $a.VideoModeDescription, $a.CurrentRefreshRate)
}

if (Get-Process -Name 'steam' -ErrorAction SilentlyContinue) {
    # Steam tourne deja (session precedente, ou reprise apres pause). Le
    # protocole steam:// est le seul moyen de lui faire ouvrir Big Picture sans
    # demarrer une seconde instance - mais l envoyer pendant une retenue reste
    # une interaction avec un Steam que l hote croit arrete, donc reteste ici
    # aussi plutot que de supposer que le controle d entree de script suffit
    # encore, 45 s plus tard.
    if (Test-SteamHold) { return }
    # The URI goes to steam.exe itself, exactly as Steam's own protocol handler
    # does it (HKCR\steam\Shell\Open\Command = steam.exe -- "%1"); the
    # running instance picks it up. Handing the bare URI to the shell instead
    # depends on a per-user default-app choice that nothing here can set, and
    # without one Windows 11 opens the "How do you want to open this?" picker
    # behind Big Picture (measured 2026-11-08, OpenWith.exe 8 s after launch).
    if ($Mode -eq 'BigPicture') { Start-Process $SteamExe -ArgumentList '--', 'steam://open/bigpicture' }
    if ($Mode -eq 'Game') {
        # Big Picture first, then the game over it: each URI is its own
        # steam.exe call, handed to the running instance in that order.
        Start-Process $SteamExe -ArgumentList '--', 'steam://open/bigpicture' -Wait
        Start-Process $SteamExe -ArgumentList '--', $Uri
        Write-Log "game requested over Big Picture: $Uri"
    }
    Write-Log 'Steam tournait deja'
    return
}
if (-not (Test-Path $SteamExe)) {
    Write-Log "AUCUN steam.exe a $SteamExe"
    return
}
$handover = Get-SteamLanguageHandover
$language = @()
if ($handover -and $handover.Name) { $language = @('-language', $handover.Name) }
# Options go before '--': everything after it is read as URIs.
if (Test-SteamHold) { return }
if ($Mode -eq 'BigPicture') { Start-Process -FilePath $SteamExe -ArgumentList (@('-bigpicture') + $language) }
elseif ($Mode -eq 'Game') {
    Start-Process -FilePath $SteamExe -ArgumentList (@('-bigpicture') + $language + @('--', $Uri))
    Write-Log "game requested over Big Picture: $Uri"
}
elseif ($language) { Start-Process -FilePath $SteamExe -ArgumentList $language }
else { Start-Process -FilePath $SteamExe }
Set-SteamLanguageWitness $handover
Write-Log "Steam demarre ($Mode)"
