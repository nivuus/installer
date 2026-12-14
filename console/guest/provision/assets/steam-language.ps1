<#
    Steam's language on a new Windows install. Dot-sourced by
    steam-launch.ps1, which uses Write-Log and calls, around its cold start:
        $handover = Get-SteamLanguageHandover    # before the STEAM.HOLD check
        ... -language $handover.Name ...         # when it has a Name
        Set-SteamLanguageWitness $handover       # after the launch

    ASCII only: 5.1 reads a .ps1 without BOM in the ANSI code page.
#>

# Steam starts in English on this guest whatever the owner's language: Windows
# is installed en-US (the LTSC medium has no other), only the user's language
# and formats are set, and SteamSetup /S writes Language=english. The owner had
# switched Steam to French by hand; the rebuild of 2026-11-30 wiped C: and with
# it that choice, so every game and, through retro's "auto" mode, every
# emulator went back to English (retro's witness: steam=french before the
# rebuild, steam=english after).
#
# Measured on the guest on 2026-12-14: writing HKCU\...\Steam\Language (or the
# HKLM copy) with Steam stopped does NOT hold - Steam starts in English and
# writes english back. `steam.exe -language french` does: the UI comes up in
# French, and a later start WITHOUT the option stays French. So the language is
# handed over once, on the first cold start of Steam after Windows was
# installed, and never again: a language the owner later picks in Steam stays
# theirs. The witness lives on C:, which a rebuild recreates - exactly when the
# choice is lost.
$SteamLanguageWitness = 'C:\nivuus\state\steam-language.txt'

# Steam's own table (partner.steamgames.com/doc/store/localization/languages,
# read 2026-12-14): "Web API language code" -> "API language code", the name
# steam.exe and the registry use. Arabic is in that table but Steam's UI is not
# translated into it, so it cannot be chosen to run Steam: left out on purpose.
$SteamLanguages = @{
    'bg' = 'bulgarian'; 'zh-CN' = 'schinese'; 'zh-TW' = 'tchinese'; 'cs' = 'czech'
    'da' = 'danish'; 'nl' = 'dutch'; 'en' = 'english'; 'fi' = 'finnish'
    'fr' = 'french'; 'de' = 'german'; 'el' = 'greek'; 'hu' = 'hungarian'
    'id' = 'indonesian'; 'it' = 'italian'; 'ja' = 'japanese'; 'ko' = 'koreana'
    'ms' = 'malay'; 'no' = 'norwegian'; 'pl' = 'polish'; 'pt' = 'portuguese'
    'pt-BR' = 'brazilian'; 'ro' = 'romanian'; 'ru' = 'russian'; 'es' = 'spanish'
    'es-419' = 'latam'; 'sv' = 'swedish'; 'th' = 'thai'; 'tr' = 'turkish'
    'uk' = 'ukrainian'; 'vi' = 'vietnamese'
}

# The Steam name for a BCP-47 tag as Windows writes it, or '' when Steam has no
# UI in that language. Windows tags carry what Steam's codes leave implicit:
# a script for Chinese (zh-Hans-CN, zh-Hant-TW), a region for everything else.
function ConvertTo-SteamLanguage([string]$Tag) {
    $parts = $Tag -split '-'
    $primary = $parts[0].ToLowerInvariant()
    if ($primary -eq 'zh') {
        if ($parts -contains 'Hant' -or $parts -contains 'TW' -or $parts -contains 'HK' -or $parts -contains 'MO') { return 'tchinese' }
        return 'schinese'
    }
    if ($primary -in 'nb', 'nn') { return 'norwegian' }
    if ($primary -eq 'pt' -and $parts -contains 'BR') { return 'brazilian' }
    # Steam splits Spanish in two: Spain, and every other region (es-419).
    if ($primary -eq 'es' -and $parts.Count -gt 1 -and $parts[-1] -ne 'ES') { return 'latam' }
    if ($SteamLanguages.ContainsKey($primary)) { return $SteamLanguages[$primary] }
    return ''
}

# What this cold start hands Steam: $null once the language was handed over on
# this Windows install, '' when the owner's language has no Steam UI, else the
# Steam name. Reads only: the witness is written after the launch, so a start
# skipped by a library sync (STEAM.HOLD) does not use up the handover.
function Get-SteamLanguageHandover {
    if (Test-Path $SteamLanguageWitness) { return $null }
    $tag = (Get-WinUserLanguageList | Select-Object -First 1).LanguageTag
    return [pscustomobject]@{ Tag = $tag; Name = (ConvertTo-SteamLanguage $tag) }
}

function Set-SteamLanguageWitness($Handover) {
    if (-not $Handover) { return }
    Set-Content -Path $SteamLanguageWitness -Encoding ASCII `
        -Value "windows=$($Handover.Tag)`nsteam=$($Handover.Name)"
    if ($Handover.Name) {
        Write-Log "first Steam start on this Windows install: language $($Handover.Name) (Windows user language $($Handover.Tag))"
    } else {
        # Said in the log, so an English Steam is never a silent mystery.
        Write-Log "Windows user language '$($Handover.Tag)' has no Steam UI translation: Steam keeps its own language"
    }
}
