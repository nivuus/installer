# Cloud-gaming host (Apollo + SudoVDA) and Ollama

### Cloud-gaming host = Apollo (Sunshine fork) + SudoVDA virtual display (2026-07-23)

- **The active streaming host is Apollo, NOT Sunshine.** Service `ApolloService` → `C:\Program Files\Apollo\tools\sunshinesvc.exe` (binaries keep the `sunshine.exe`/`sunshinesvc.exe` names — it's a fork). Active config: `C:\Program Files\Apollo\config\sunshine.conf`; active log: `C:\Program Files\Apollo\config\sunshine.log`. The old `C:\Program Files\Sunshine\` install is a **defunct leftover** (no running service; its `sunshine.conf` with `ResolutionAutomation`/`output_name`/`dd_configuration_option=verify_only` is NOT what runs — ignore it).
- **Apollo drives its own virtual display via bundled SudoVDA** (`C:\Program Files\Apollo\drivers\sudovda\`: `install.bat`, `uninstall.bat`, `nefconc.exe`, `sudovda.cer`, `SudoVDA.inf/.dll/.cat`). With `isolated_virtual_display_option = enabled` (+ `dd_configuration_option = ensure_primary`) Apollo creates a SudoVDA display at the **client's exact requested resolution/refresh on stream start** and isolates the physical outputs — so any client (5120×1440@120 32:9, 3840×2160@120, 2856×1280@90, 2410×1080@90…) gets the correct aspect natively, no fixed resolution list needed.
- **Ultrawide/wrong-aspect bug root cause (fixed 2026-07-23)**: SudoVDA was **disabled** (device `ROOT\DISPLAY\0003`, ProblemCode 22 = `CM_PROB_DISABLED` — merely disabled, not a broken driver), so Apollo could not build the per-client display and fell back to capturing the **physical HDMI dummy plug** (EDID `BBC0104`, capped at 3840×2160 16:9; widest wide-mode 2400×1080). A 5120×1440 request could not be set → desktop stayed at a 16:9/2400×1080 mode (log: `Desktop resolution [2400x1080]` + `Failed to change display modes … trying to set modes more strictly!`). **Fix: re-enable it** — `Enable-PnpDevice -InstanceId "ROOT\DISPLAY\0003" -Confirm:$false` (→ Status OK, Problem 0). If it ever regresses after a real reboot, reinstall cleanly via Apollo's `drivers\sudovda\install.bat`.
- **The HDMI dummy plug is HDMI 2.0 (max 4K)** → it physically cannot carry 5120×1440@120 (~26 Gbps) even with an NVIDIA custom-resolution/EDID override. A **virtual display (SudoVDA) is mandatory** for ultrawide-at-120; there is no dummy-plug workaround.
- **Do NOT install a second IDD virtual display driver** (e.g. MikeTheTech's MttVDD) — Apollo specifically controls SudoVDA, a competing IDD just confuses the `ensure_primary`/isolation logic. Keep exactly one virtual-display path (SudoVDA).
- **"Game runs but the stream shows only the desktop" = game launched on the physical dummy plug, not the streamed virtual display (fixed 2026-07-23).** With `dd_configuration_option = ensure_primary` + `isolated_virtual_display_option = enabled`, Apollo created SudoVDA (5120×1440) as a *secondary* pushed to the corner while the dummy plug (3840×2160) stayed **primary at (0,0)** — so fullscreen games opened on the dummy plug (offset 0,0) while Apollo captured the SudoVDA region (log: `Capture size 5120x1440 / Offset 3840x2160 / Virtual Desktop 8960x3600`). The virtual display is created by the app's `virtual-display = True` in `apps.json`, *not* by the isolated option. **Fix in `C:\Program Files\Apollo\config\sunshine.conf`: `dd_configuration_option = ensure_only_display`** (deactivate the dummy plug, leave SudoVDA as the sole display) **+ `isolated_virtual_display_option = disabled`** (no multi-monitor corner layout). Apollo semantics (from its locale strings): `ensure_only_display` = "Deactivate other displays and activate only the specified display"; `isolated_virtual_display_option` = "Move the Virtual Display to the bottom right-most corner … isolated from all other displays" (i.e. it *keeps* the physical display active — wrong for a headless box). `headless_mode` ("all apps start in virtual display") is an alternative lever, left off. Requires an `ApolloService` restart + a Moonlight reconnect to take effect. Config backup: `sunshine.conf.bak-20260723`.
- **"Desktop" app auto-maximizes the Steam window (2026-07-23).** The Apollo `Desktop` app (`apps.json`) launches plain `steam.exe` (NOT `-bigpicture` — user wants the normal client, just maximized) with a `prep-cmd` `do` that detaches `C:\Apollo-scripts\maximize-steam.ps1` (waits for the top-level window titled exactly `Steam` and repeatedly `ShowWindow(SW_MAXIMIZE)` for 30 s — Session-0/WinRM can't do this, it must run in the streaming session via the prep-cmd). `apps.json` hot-reloads on client connect (no restart needed). The separate `Steam Big Picture` app (`-bigpicture` + `nomousy`) is untouched. Backup: `apps.json.bak-20260723`. If Steam's main-window title ever changes, the matcher in the script must be updated.

- **Client/HDR ceilings measured 2026-08-22 — 4K120 is impossible, HDR is a no-op.** The TV client ("Télévision", Moonlight built into the TV, WiFi 5 GHz VHT80 @ -35 dBm / 866 Mbit/s PHY) fails 4K@120 with Moonlight **`error -5` at "video stream establishment"**: it aborts before emitting a single UDP packet, so Apollo logs `CLIENT CONNECTED` → `CLIENT DISCONNECTED` 300 ms later → `Initial Ping Timeout` and never builds a session encoder. **Read that signature as a client-side decoder failure, never as a network fault** — the host side succeeded completely (SudoVDA created at 3840x2160@120, NVENC H.264/HEVC/AV1 all probed OK, link 8x oversized for the 113 Mbps asked). The session history in `sunshine.log` is the factorial proof: 4K60 ✓, 1080p120 ✓, 4K120 ✗. A "4K 120 Hz" TV accepts 4K120 on its *HDMI input* while its **application decoder (MediaCodec) caps at 4K60** — 120 Hz is only reachable at reduced resolution. Use **4K60** or **1080p120**.
- **HDR cannot work on this VM — do not chase it in config.** *(Measured on Windows Server 2022; superseded for LTSC 26100 — see the next bullet.)* SudoVDA supports HDR only on **Windows 11 24H2** ("HDR is not supported on Windows 10"); the guest is **Windows Server 2022 build 20348 = Windows 10 21H2 base**. Every stream logs `HDR enable failed for display \\.\DISPLAY5` (plus `HDR revert failed` at teardown — the API fails in *both* directions), the display reports `"hdr_state": null`, and the captured desktop stays `Bits Per Color: 8` / `DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709` (Rec.709) / `Max Luminance: 270 nits`. **The trap: requesting HDR still looks like it works.** Apollo sees `Client dynamicRange: 1` and dutifully encodes AV1/HEVC **10-bit** but with `Color coding: SDR (Rec. 709)` — the TV gets a 10-bit *SDR* stream it may render as washed-out fake HDR, costing bitrate and latency for zero gain. **Leave HDR OFF client-side.** `HKLM\SOFTWARE\SudoMaker\SudoVDA` (`hdrBits`) is absent = driver defaults, not a misconfiguration; setting it changes nothing on a Win10-based build. Real fix = move the guest to Windows 11 24H2 (Server 2025 shares the 26100/24H2 base but its Advanced Color support is **unverified**). **Alternatives investigated 2026-08-22, all closed**: swapping SudoVDA for `VirtualDrivers/Virtual-Display-Driver` (the only IDD advertising 8/10/12-bit HDR) hits the same wall — its maintainer states HDR exists "in the Windows 11 version, but not Windows 10"; a physical HDR dummy plug is dead too, since the installed **HDP-V104 EDID is a bare 128-byte block with zero CTA-861 extension** (no HDR static metadata block at all), and the OS-level API already fails regardless of display: probed from the **interactive** session, `DisplayConfigGetDeviceInfo(GET_ADVANCED_COLOR_INFO)` returns **rc=31 `ERROR_GEN_FAILURE`, supported=0, bpc=0**. To probe display APIs at all you must go through `schtasks /create /tn X /tr "cmd /c powershell -File ..." /ru Administrateur /it /f` + `schtasks /run` — over WinRM (session 0) `QueryDisplayConfig` reports `paths=0` even mid-stream, while the same call in session 1 reports `paths=1`. Only **one** IDD is live (`ROOT\DISPLAY\0003` = SudoVDA, status OK); the `MTT1337` ("VDD by MTT") EDID under `HKLM\SYSTEM\CurrentControlSet\Enum\DISPLAY` is a **stale registry leftover**, not a second active driver — do not "fix" it.

- **HDR VERDICT — Windows 11 IoT Enterprise LTSC 2024 (build 26100) REMOVES the blocker. Measured 2026-08-22 on the real passthrough GPU.** A throwaway domain `Windows-LTSC-test` was installed unattended from the LTSC medium (Secure Boot + vTPM 2.0 + RTX 4070 passthrough, all three verified together for the first time), the NVIDIA 610.88 driver and SudoVDA were provisioned, and the Advanced Color probe ran in **session 1**:

  ```
  sizes rc=0 paths=2 modes=4
  target=0     rc=0 supported=0 enabled=0 bpc=8 outputTechnology=4294967295 name=
  target=12544 rc=0 supported=1 enabled=0 bpc=8 outputTechnology=5          name=HDP-V104
  ```

  **`rc=0`, against the `rc=31 ERROR_GEN_FAILURE` this host has always returned.** That single field is the verdict: `DisplayConfigGetDeviceInfo(GET_ADVANCED_COLOR_INFO)` now *works*. Reading only `supported=` conflates a healthy "this display is not HDR" with a broken "the API failed" — the two differ in `rc` alone. `target=12544` is the HDMI dummy plug on the passed-through card (`outputTechnology=5`, EDID name `HDP-V104`); `target=0` with no name is the emulated QEMU VGA the domain carries so the unattended install is not blind.

  `supported=1` on the dummy plug is better than predicted. **`enabled` stays 0 and `bpc` stays 8** even after a `Win+Alt+B` toggle: the HDP-V104 EDID is a bare 128-byte block with no CTA-861 extension, so Windows reports the stack as capable but cannot light HDR on a sink that never advertises receiving it. Getting `enabled=1 bpc=10` needs a real HDR sink (a cable to the TV) or a SudoVDA virtual display — the latter only exists once Apollo starts a stream, which is sub-project B.

  **Activation works**: `slmgr /dli` → `IoTEnterpriseS edition, VOLUME_MAK channel, License Status: Licensed`. That closes the spec's "a retail-resold IoT LTSC key may not activate" risk.

  Cosmetic trap: the registry `ProductName` reads `Windows 10 IoT Enterprise LTSC 2024` on this build. The HAL and `ver` both say `10.0.26100`, i.e. Windows 11 24H2 — do not read the product string as evidence of the wrong OS.

- **HDR CONFIRMED END-TO-END ON THE SudoVDA VIRTUAL DISPLAY (2026-08-22, second throwaway guest).** The A verdict left one link unmeasured — the virtual display only exists while Apollo streams, so it could not be probed then. It has now been measured, on the real passthrough GPU, with Apollo 0.4.6 installed and a Moonlight client driving a live stream:

  ```
  [avant] target=256 rc=0 supported=1 enabled=0 bpc=8  name=nivuus-probe
  set     target=256 rc=0
  [apres] target=256 rc=0 supported=1 enabled=1 bpc=10 name=nivuus-probe
  ```

  **`enabled=1` and `bpc=10`** — real 10-bit HDR, against the `enabled=0 bpc=8` ceiling the HDMI dummy plug can never pass. `paths=1`: with `dd_configuration_option = ensure_only_display` the virtual display was the *only* active one, both the dummy plug and the emulated VGA deactivated. Apollo's own log agrees (`Display is HDR: true`). Identity is nailed down, not deduced: `DISPLAY\SMKD1CE\…UID256_0`, manufacturer `SMK` = SudoMaker, `UID256` = the probed `target=256`.

  **The dummy plug is therefore obsolete for HDR and can be unplugged.** Its EDID is a bare 128-byte block; SudoVDA's, extracted straight from `SudoVDA.dll` at offset `0xd090`, carries a full CTA-861 extension: HDR Static Metadata block with `ET=0x0f` (gamma SDR + gamma HDR + **PQ/ST 2084** + **HLG**), SMD type 1, max luminance ~3800 cd/m², plus a Colorimetry block advertising **BT.2020** RGB/YCC/cYCC. That EDID can be read offline from the driver file — no VM needed to re-check it.

  ⚠️ **Two things the measurement does NOT settle.** (1) The probe *forced* the state with `DISPLAYCONFIG_SET_ADVANCED_COLOR_STATE` (type 10) rather than waiting on the client, deliberately: the host-side Moonlight decodes in software and its `dynamicRange` flickered 0/1, which would have produced a false negative indistinguishable from a real one. What is proven is that **Windows 26100 can light HDR on this display**; that the TV's request drives it end-to-end is a separate, smaller question. (2) **Cold boot with zero displays is still untested** — the throwaway domain carries an emulated QEMU VGA that the production domain lacks, so "no dummy plug, no stream running" never occurred. Cheap mitigation for the new domain: **keep an emulated video device**. The two coexist fine and Apollo deactivates the VGA during streams, as `paths=1` shows.

  Two side findings from the same run. **Apollo 0.4.6 dropped HTTP Basic on `/api/*`**: `GET /api/config` and `POST /api/pin` both return 401 with Basic, and authentication now goes through `POST /api/login` → `Set-Cookie: auth=…`. The Pomerium route for `game.allanic.me` injects `Authorization: Basic …` (`/opt/nivuus/Pomerium/config.yaml`), so **that route breaks the day Apollo is upgraded** — plan a cookie/session path or keep the pinned version. And the SudoVDA driver is the **`Virtual Display Driver (HDR)`** build (its PDB path says so), declares `UmdfExtensions = IddCx0102`, and reads a `hdrBits` registry knob — the low IddCx revision did *not* prevent HDR, so do not treat it as a blocker.

  ✅ **The 24H2 OOBE fix is VERIFIED (2026-08-25).** With `Microsoft-Windows-International-Core` in the `oobeSystem` pass, an ISO rebuilt by `build.py` walks from boot to the logged-on desktop with **zero keypresses** and the French locale applied. The measurement is a controlled pair the same afternoon: the 22/08 ISO (without the component) stopped on "Is this the right country or region?" then on the keyboard page and needed three `virsh send-key KEY_ENTER`; the rebuilt one stopped on neither.

- **`winvm` quoting is solved: use `powershell -EncodedCommand <base64 UTF-16LE>`.** `winvm` joins `$*` into a single cmd string, so nested quotes/`$` in PowerShell one-liners get mangled (`$l=Get-Content` arrives as `=Get-Content`; a `|`-separated `-Pattern` splits into separate commands). Encode instead: `B=$(iconv -f UTF-8 -t UTF-16LE s.ps1 | base64 -w0); winvm "powershell -NoProfile -EncodedCommand $B"`. Budget **~3 min** for anything using `Add-Type` (C# compile over WinRM) — a 2 min timeout kills it mid-compile. Caveat: WinRM runs in **session 0**, where `QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS)` returns **0 paths even mid-stream**, so display-topology probing must run in the interactive session (scheduled task with `/IT`), never over WinRM.

### One Moonlight entry per game: the Apollo library (2026-12-13)

`nivuus-guest-apollo-library.timer` (5 min) runs `console/guest/apollo_library_sync.py`.
Each pass publishes every installed Steam game whose Steam metadata type is `game`
(api.steamcmd.net, cached for 30 days in `/var/lib/nivuus/apollo-library/`), plus every
non-Steam shortcut, the emulated games `retro sync` writes, into `D:\state\apollo\apps.json`.
The two fixed entries come first, the owner's web-UI entries last and untouched. Things that are not obvious:

- **Launch and exit keep the detached/cmd split.**
  - `detached` = `steam-launch.ps1 -Mode Game -Uri steam://rungameid/<id>`.
  - `cmd` = `game-session.ps1`, which only watches the game. For a Steam game it reads
    `HKCU\...\Steam\Apps\<id>\Running`. For a shortcut it matches the process command line
    against the launch options. Its exit closes the stream, and Steam stays up.
- **Reloading.** Every write through `POST /api/apps` kills the running session.
  `POST /api/apps/close` makes an idle Apollo re-read `apps.json` (`terminate()` calls
  `refresh`, measured), so the sync writes the file and closes only while `current_app` is
  empty. A deferred reload persists in `reload-pending`.
- **Stable identities.** The uuid is uuid5 over `steam:<appid>` or `shortcut:<appid>`.
  The Moonlight id hashes the name and the cover bytes, so a cover is written once.
  A console badge goes into the cover's file name (`<key>.<system>-<digest>.png`).
- **Console badge.** An emulated game's cover carries its console's colour logo in the
  bottom-left corner, on an opaque dark plate. The logos come from ES-DE `system-logos`, are pinned to
  one commit, and are fetched as ONE archive: 23 raw files trip gitlab.com's
  `unauthenticated_traffic_per_ip` (429). They are never vendored, because the repository states
  no licence and the logos are trademarks. They are rasterised with `rsvg-convert` and cached in
  `/var/lib/nivuus/apollo-library/badges/`. The key is retro's system id taken from the launch
  options (`ryujinx.switch` gives `switch`), never the tags, which are display words in the
  owner's language. PS5 has no ES-DE logo, so its covers get no badge. A logo that only failed
  to arrive leaves the entry's current cover in place (`render()` falls back to the previous
  `image-path`), so the Moonlight id changes once, not twice.
- **`current_app` in `GET /api/apps` is a cached value, not a liveness check**
  (`get_running_app_uuid()`). Only `proc_t::running()` notices that an app ended, then
  terminates it and re-reads `apps.json`. It runs from the stream loop every 150 ms, which
  is why quitting a game closes a live session, and from a paired client's `/serverinfo`.
  An app launched through the API with no client stays "current" until a client polls.
  That is harmless: opening Moonlight is the poll, and it reloads the list at the same time.
  Measured 2026-12-13: WorldBox and Pac-Man (NES), launch, then quit, then the session ended.
- **ES-DE logos honour a 429**: the `Retry-After` is kept in `badges/<commit>/not-before`
  across passes. Polling gitlab.com while blocked kept this host refused for an hour.
- **`moonlight list` (the CLI) shows the client's cached list, not the server's.**
  Ask the server instead: `GET https://<guest>:47984/applist` with the paired client
  certificate from `Moonlight.conf`.
- **`winrm_exec.py ps -`** reads the script from stdin. A single argv string is capped
  at 128 KiB (E2BIG), and a covers job carrying icons exceeds it.
- **Provisioning copied the Apollo scripts ReadOnly** (attribute carried over from the CD-ROM
  medium). `25-apollo.ps1` now clears it, and the sync clears it on consoles provisioned earlier.

### Ollama dockerisé + API universelle sécurisée (2026-07-17)

- **ollama tourne en Docker** (`/opt/nivuus/ollama/docker-compose.yml`): conteneur `nivuus-ollama` (host network, bind **127.0.0.1:11434**, GPU via `deploy.resources`, keep_alive=-1, **OLLAMA_CONTEXT_LENGTH=16384 + KV cache q8_0** (les clients /v1 type Qwen Code ne demandent pas de num_ctx → sans ça, défaut 4096 et troncature silencieuse), modèles montés depuis `/usr/share/ollama/.ollama`) + `nivuus-ollama-proxy` (nginx, **:11435 = API universelle compatible OpenAI `/v1`**, auth Bearer; clé dans `/root/.config/nivuus/ollama-api.key` et `.env`, mode 600). Le service systemd `ollama` hôte est **disabled** (binaire conservé). WAN bloqué par les zones firewalld (external/public REJECT), LAN home autorisé.
- **Cycle GPU**: hook `bind-vfio-gpu.sh` fait `docker compose stop ollama` (plus de relance CPU pendant le gaming — l'ancien hook relançait ollama en CPU, gâchant le budget RAPL 50 W); hook `rebind-host-gpu.sh` fait `docker compose up -d` (recrée avec GPU). Self-heal dans `vm-idle-shutdown.sh`: VM off + conteneur down → `up -d` (couvre le boot). `gpu-off.override.yml` permet un lancement CPU manuel (`-f docker-compose.yml -f gpu-off.override.yml`).
- **Modèle**: `qwen3:14b` (9,3 GB) pour contrôle domotique/tool-calling. **Intégré dans HA** (intégration ollama native, entry `01KXQZ94NA6J956HDKSW72KZG5` → `conversation.qwen3_local` avec **llm_hass_api=assist** (contrôle domotique actif), think=false, num_ctx=8192 + `ai_task.qwen3_ai_task`). Config par API: flows REST `/api/config/config_entries/flow` + subentries `/api/config/config_entries/subentries/flow` (reconfigure = même POST + `subentry_id`); liste subentries via WS `config_entries/subentries/list`. Testé E2E: 9,7 s sur CPU; attendu 1-2 s sur GPU. NB: pendant que la VM a le GPU, l'agent HA local est down/lent → prévu de basculer sur Gemini (automatisation à faire).

See `docs/system-audit.md` for complete infrastructure documentation.

## Keeping the game in front of the stream (2026-12-14)

Three measured causes of "the game goes back to the desktop", all in one Spyro session:

- **Session tasks must not open a window in session 1.** `powershell.exe -WindowStyle Hidden`
  creates its console before hiding it; a fullscreen game loses the foreground and minimises.
  Every session task (stages 30, 34, 40) now runs through `conhost.exe --headless`
  (`provision/assets/session-task.ps1`). The agent's window hook in `C:\nivuus\agent.log`
  (`window DISCARDED ... processus=...`) is the cheapest oracle: it logs every window that
  appears in the session, with its process, to the millisecond.
- **A per-game entry opens Big Picture under the game** (`steam-launch.ps1 -Mode Game`):
  `-bigpicture -- <uri>` on a cold start, `steam://open/bigpicture` then the URI on a running
  Steam. Both measured on the guest.
- **"Pick an app" (OpenWith.exe) opened 80 ms after Apollo plugged its virtual X360 pad.**
  Windows opens the Game Bar on every Xbox pad connect, and LTSC has none. GameDVR off and
  `UseNexusForGameBarEnabled=0` changed nothing (measured). Stage 45 now registers
  `ms-gamebar`, `ms-gamebarservices` and `ms-gamingoverlay` under `HKLM\SOFTWARE\Classes`
  with `systray.exe` (exits at once, no window) and `NoOpenWith`. Tested in session 1:
  launching both links opened nothing.

**Steam's language** cannot be set through `HKCU\...\Valve\Steam\Language` (Steam writes
`english` back at start, measured). `steam.exe -language <name>` sets it and it persists.
`steam-language.ps1` hands it over once per Windows install, from the Windows user language,
mapped with Steam's documented table; retro's `auto` mode then follows Steam.

## Quit closes the game, a disconnect does not (2026-12-16)

Each generated entry carries `prep-cmd: [{do: "", undo: "game-session.ps1 <args> -Close"}]`.
Apollo 0.4.6 runs prep `undo` commands in `proc_t::terminate` (Quit in Moonlight, or another
entry started) and only `state-cmd` undo commands in `proc_t::pause` (plain disconnect). An
empty `do` is skipped, so nothing delays the launch (the apps.json.j2 rule against prep-cmd is
about `do`). Before this, quitting Spyro then starting DiRT left Spyro playing underneath.
`-Close` finds the game's processes (Steam: executables under the app's `installdir` in any
library; shortcut: the launcher carrying the ROM and its descendants), calls
`CloseMainWindow`, waits 15 s, then ends what is left, like Apollo does for its own apps.
Measured: Spyro closed by itself in 9 s.

The **Steam Big Picture** entry carries the same `do: ""` prep-cmd with
`undo: "game-session.ps1 -RunningSteamGame -Close"`: it cannot know which game will be played
in it, so `-RunningSteamGame` closes the one Steam reports in `HKCU\Software\Valve\Steam`
`RunningAppID` (0 = none, logged and nothing closed). Before it, DiRT Showdown opened from
Big Picture was still running after Quit (2026-12-16). The Desktop entry closes nothing.
