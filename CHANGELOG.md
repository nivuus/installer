# Changelog

Historique des versions et modifications de Nivuus.

## [Non publié]

### Ajouté
- Boîte noire : santé du lien PCIe de la carte graphique, montée sur une
  rallonge (riser). Pour la carte et son port, les totaux d'erreurs AER
  (corrigées, non fatales, fatales), et pour le port la vitesse et la largeur
  négociées. Toute hausse d'un total est écrite dans le journal.
- Boîte noire : état de l'onduleur (statut, tension secteur, charge, batterie)
  relevé toutes les 2 s par NUT, et chaque changement de statut écrit dans le
  journal, pour savoir au prochain gel si le secteur a bougé.
- `nivuus-bios` : liste et modifie les réglages du BIOS depuis Linux, à partir
  du menu de configuration décompilé de la version exacte du BIOS. Les
  conditions d'affichage sont évaluées comme dans le menu, chaque valeur est
  validée, la variable est sauvegardée avant l'écriture puis relue.
- Limites de puissance du CPU relevées à 80 W en continu et 90 W en pointe
  (au lieu de 60/68 W ; 100 W en pointe essayé puis écarté, le ventilateur du
  boîtier atteignant son maximum en jeu ; 85 W en continu ramené à 80 W
  pour garder de la marge en été), après changement de pâte thermique et pose d'un cadre
  de contact : 76 °C en régime établi à 85 W tous cœurs. Le script du dépôt
  reprend aussi la courbe de ventilateurs « silence d'abord » qui tournait
  déjà sur l'hôte depuis juillet.
- Boîte noire : températures de tous les composants qui en exposent une —
  sondes CPUTIN et AUXTIN0 de la carte mère, cartes Wi-Fi ath10k, disques
  SATA (module `drivetemp`, chargé au démarrage) et GPU NVIDIA. Les capteurs
  lents sont interrogés toutes les 30 s hors du fil d'échantillonnage : un
  périphérique bloqué laisse un trou, il ne fige plus l'enregistrement.
- Contrat `nivuus.dev/v1` : `requires.packages` déclare les packages
  pré-requis. Les installations sont ordonnées topologiquement, et un
  pré-requis manquant est refusé au wizard plutôt qu'en cours d'installation.

### Corrigé
- Invité Windows : le provisionnement ouvre au bureau à distance (`desk`) le
  pare-feu Windows en UDP entrant, pour `agent.exe` seul et depuis
  192.168.0.0/16. Sans cette règle, toute fenêtre ouverte depuis `desk`
  restait noire sur un invité reconstruit. L'étape finale vérifie la règle ;
  version de provisionnement B6.
- `nivuus update` installe les paquets apt que déclare la nouvelle version
  et qui manquent sur la machine, avant de lancer ses hooks ; un échec d'apt
  refuse la mise à jour sans rien poser. Jusqu'ici la mise à jour
  n'installait rien et ne signalait que les paquets ajoutés : `coturn`, déclaré
  par `desk` depuis sa première version, n'avait jamais été installé et le
  relais TURN ne fonctionnait pas.
- `ha` (CLI Home Assistant) sans `jq` : `automation get/edit/rename/delete/trace`,
  `scene get/edit/delete`, `automation category` et `automation icon` s'arrêtent
  en disant que `jq` est requis, avant toute requête, au lieu de répondre à tort
  « may be YAML-based » ou « no category set ». Le test de caractérisation ne
  dépend plus de l'ordre dans lequel le shell abandonne un tube.
- Console : l'installation de Windows démarre sans aucune touche. Le support
  d'installation est servi au premier démarrage seulement, sans l'invite
  « Press any key to boot from CD or DVD », puis la machine démarre sur son
  disque. Les douze appuis sur Entrée envoyés au jugé sont supprimés : le
  30/11 ils avaient manqué l'invite et ouvert les menus du micrologiciel.
- Console : une réinstallation redémarre sur son disque. Le micrologiciel de
  la machine virtuelle fait désormais confiance aux certificats Secure Boot
  2023 de Microsoft (en plus de ceux de 2011) et reçoit la liste de
  révocation actuelle ; le gestionnaire de démarrage laissé sur le disque par
  les mises à jour de Windows, signé en 2023, était refusé en silence.
- Moteur d'installation : `--stop-after plan` fait un vrai essai à blanc
  (détection du matériel, planification des packages, disque cible intact).
  La documentation présentait `--stop-after partition` comme un essai « sans
  toucher au disque », alors que cette valeur efface le disque configuré
  (`wipefs -a`, `sgdisk --zap-all`) avant de s'arrêter.
- Console : Big Picture ouvre de nouveau sans fenêtre « Ouvrir avec »
  quand Steam tourne déjà. Le lien `steam://open/bigpicture` est confié à
  `steam.exe` au lieu de passer par les associations de Windows.
- Console : encodage NVENC en une seule passe dans Apollo. En deux passes,
  l'encodeur dépassait son délai dès qu'un jeu saturait le GPU, et la TV
  affichait un écran noir toutes les quelques secondes.
- Réveil de la VM à froid : `handle-vm-start.sh` cherchait l'adresse de
  la VM par `virsh domifaddr`, qui ne répond jamais sur ce pont, et appelait
  `firewall-cmd --wait`, refusé par firewalld 2.x. Chaque réveil d'une VM
  éteinte réussissait puis sortait en erreur au bout de 180 s, laissant
  `nivuus-vm-wake.service` en échec. Le script laisse désormais les
  redirections au hook libvirt `started/begin` et vérifie qu'elles sont posées.

### Modifié
- Une clé inconnue sous `requires:` est désormais une erreur de manifeste.
  Aucun manifeste existant n'est concerné.

### Supprimé
- `scripts/ups-shutdown.sh` : il n'était déployé par rien, et sa copie
  attendait une VM nommée `win10` au lieu de `Windows`. Le script d'arrêt
  sur batterie est désormais livré par le paquet `nivuus/mqtt`, dont l'agent
  et `upsmon` l'appellent (`/opt/mqtt-system-agent/scripts/ups-shutdown.sh`).

## [2.1.0] - 2026-04-09

### Optimisé
- **Temperatures idle CPU réduites** (~63°C → estimé ~40-45°C)
  - P-cores: governor `performance` → `powersave` (intel_pstate monte toujours à 3600 MHz sous charge)
  - P-cores EPP: `performance` → `balance_power` (réduit tensions idle)
  - E-cores EPP: `balance_performance` → `power` (efficacité maximale)

- **Courbe de ventilation plus agressive** (nct6798)
  - Ancienne: 20°C/20% → 70°C/70% → 75°C/100%
  - Nouvelle: 35°C/30% → 50°C/50% → 60°C/75% → 70°C/90% → 80°C/100%
  - Détection dynamique du hwmon nct6798 (plus robuste aux changements d'index)

### Amélioré
- **Script `optimize-cpu-thermal.sh`**
  - Ajout configuration EPP (Energy Performance Preference) par core
  - Ajout optimisation courbe ventilateur intégrée au script
  - Affichage EPP dans le tableau de status
  - Prédiction températures idle dans le résumé

- **C-states CPU débloqués** (`/etc/kernel/cmdline`)
  - `intel_idle.max_cstate=1` → `intel_idle.max_cstate=3` (autorise C1E + C6)
  - Permet aux cores de dormir quand la VM est idle (bureau Windows, pas de jeu)
  - KVM `halt_poll_ns=200μs` préserve la latence gaming automatiquement
  - **Nécessite un reboot** pour prendre effet

### Notes
- Pâte thermique à remplacer (serveur 24/7 depuis >6 mois)

---

## [2.0.0] - 2025-10-18

### Ajouté
- **Optimisation thermique complète** CPU
  - Limitation P-cores à 3600 MHz (objectif 80°C atteint)
  - Limitation E-cores à 2000 MHz avec governor powersave
  - Service systemd pour persistance au boot
  - Tests de validation thermique automatisés

- **Optimisation GPU**
  - Activation Dynamic P-State pour RTX 4070
  - Réduction consommation idle: 38W → 3.9W (-89%)
  - Documentation complète activation P-States

- **Documentation complète**
  - `docs/thermal-optimization.md` - Guide optimisation thermique
  - `docs/vm-configuration.md` - Configuration QEMU/KVM détaillée
  - `docs/test-results.md` - Résultats tests réels
  - `QUICKSTART.md` - Guide démarrage rapide
  - `README.md` - Documentation principale

- **Scripts d'installation**
  - `install.sh` - Installation complète automatisée
  - `scripts/optimize-cpu-thermal.sh` - Optimisation thermique
  - `scripts/validate-install.sh` - Validation installation
  - `tests/stress-test.sh` - Test de charge combiné

- **Configurations**
  - `configs/vm-template.xml` - Template VM Windows
  - `configs/grub-example.conf` - Configuration GRUB exemple
  - `configs/systemd/cpu-thermal-optimization.service` - Service systemd

### Modifié
- **Configuration VM** (Breaking Change)
  - Changement: 16 vCPUs → 14 vCPUs (tous P-cores)
  - Emulator threads: CPUs 12-15,20-23 → 14-15 (isolés)
  - Raison: Élimination contention avec host OS
  - Impact: Résolution problème fans bruyants

- **CPU Pinning**
  - vCPUs 0-13 → Physical CPUs 0-13 (1:1 mapping)
  - Emulator + IOthreads → CPUs 14-15
  - Tous les threads VM sur CPUs isolés (0-15)

### Optimisé
- **Consommation électrique**
  - Idle: 75W → 28W (-47W, -63%)
  - Gaming: Réduction -40W moyenne

- **Thermique**
  - CPU Package max: 100°C → 78-80°C (-20°C)
  - E-cores: Réduction -3 à -7°C
  - Système silencieux (<40 dB vs 60+ dB)

### Corrigé
- **Issue #1**: Fans à fond pendant downloads VM
  - Cause: Emulator threads sur E-cores non isolés
  - Fix: Migration emulator vers P-cores isolés (14-15)
  - Status: ✅ Résolu

- **Issue #2**: Thermal throttling CPU
  - Cause: Fréquence stock trop élevée (5200 MHz)
  - Fix: Limitation progressive → 3600 MHz (80°C exact)
  - Status: ✅ Résolu

- **Issue #3**: Consommation idle excessive
  - Cause: GPU P0 permanent + E-cores performance mode
  - Fix: Dynamic P-State + E-cores powersave
  - Status: ✅ Résolu

### Performance
- **CPU**: -30% (benchmarks synthétiques)
- **Gaming**: -3% à -12% FPS (selon jeu, acceptable)
- **Latence réseau**: <1ms (LAN VM↔Host)
- **Stabilité**: Aucun throttling sous charge

### Tests
- Test P-cores seuls: 80°C ✅
- Test E-cores seuls: 47°C ✅
- Test combiné E+P: 78°C ✅ (2°C marge)
- Test GPU: ⚠️ Incomplet (nécessite benchmark réel)

## [1.0.0] - 2024-XX-XX

### Initial Release

- Configuration basique QEMU/KVM
- GPU Passthrough RTX 4070 (VFIO)
- CPU Pinning manuel
- 16 vCPUs (12 P-cores + 4 E-cores)
- Isolation CPUs via isolcpus
- Fréquences CPU stock (pas d'optimisation thermique)

### Problèmes Connus v1.0
- ❌ Températures atteignant 100°C sous charge
- ❌ Fans bruyants pendant downloads
- ❌ Consommation idle élevée (75W)
- ⚠️ Thermal throttling occasionnel

---

## Notes de Migration

### 1.0 → 2.0

**Breaking Changes:**
- Configuration VM modifiée (14 vCPU vs 16)
- CPU pinning modifié
- Nécessite mise à jour XML VM

**Migration:**
```bash
# Backup configuration actuelle
virsh dumpxml Windows > ~/Windows-v1-backup.xml

# Éditer configuration avec nouveau pinning
virsh edit Windows

# Ou utiliser le nouveau template
virsh undefine Windows
virsh define /home/mallanic/Projects/Nivuus/configs/vm-template.xml
```

**Post-Migration:**
```bash
# Installer service thermal
sudo cp /home/mallanic/Projects/Nivuus/configs/systemd/cpu-thermal-optimization.service \
        /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cpu-thermal-optimization.service

# Valider
sudo /home/mallanic/Projects/Nivuus/scripts/validate-install.sh
```

---

## Roadmap

### Version 2.1 (À venir)
- [ ] Support AMD CPUs (Ryzen 7000+)
- [ ] Script auto-detection hardware
- [ ] Optimisation réseau avancée (SR-IOV)
- [ ] Monitoring dashboard (Grafana)
- [ ] Backup/restore automatisé

### Version 3.0 (Futur)
- [ ] Multi-VM support
- [ ] Load balancing dynamique
- [ ] GPU scheduling intelligent
- [ ] Container integration (Docker)
- [ ] Web UI pour configuration

---

## Support

Pour signaler des bugs ou demander des features:
- GitHub Issues: https://github.com/mallanic/Nivuus/issues
- Documentation: `/home/mallanic/Projects/Nivuus/docs/`

---

## Auteurs

- **mallanic** - Développement et optimisations

## Licence

MIT License - Voir LICENSE file
