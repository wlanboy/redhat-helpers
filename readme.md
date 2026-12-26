# redhat-helpers

Sammlung von Bash-Skripten zum Einrichten von RHEL 9 Servern für den Betrieb
von Containern via Podman und Kubernetes-Test-Clustern via kind.

## Inhalt

### scripts/

- **create-ssh-user.sh** – Legt interaktiv einen neuen Linux-User an und
  richtet SSH-Key-Login ein (`~/.ssh/authorized_keys` mit korrekten
  Rechten). Muss als root ausgeführt werden.
- **install-podman.sh** – Installiert Podman + podman-compose auf RHEL 9,
  konfiguriert optional eine interne Nexus/Artifactory Registry (inkl.
  insecure SSL und unqualified-search-registry) sowie ein eigenes
  Storage-Verzeichnis (graphroot) inklusive SELinux-Labeling. Muss als
  root ausgeführt werden.
- **manage-user-units.sh** – Listet alle systemd User Units
  (`systemctl --user`) durchnummeriert auf und bietet an, alle Units oder
  eine einzelne per Nummer zu starten, zu stoppen oder neu zu starten.
  Läuft im normalen User-Kontext, kein root nötig.
- **show-journal-errors.sh** – Fragt interaktiv einen Zeitraum ab (letzte
  Stunde/24h/7 Tage/seit Boot/eigene Angabe) und zeigt Journal-Einträge
  mit Priorität err oder höher: erst eine Zusammenfassung mit Fehleranzahl
  pro Unit, danach die vollständigen Log-Einträge. Braucht Lesezugriff auf
  das System-Journal, ggf. mit sudo ausführen.

### unit/

Python-Pendant zu `manage-user-units.sh` mit mehr Funktionsumfang
(enable/disable/delete, Namensfilter, Fehler-/Warnungs-Check per
Journal, Unit-Generator für Java-/Python-Anwendungen). Siehe
[unit/userunits.md](unit/userunits.md). Was in User Units anders ist als in
System Units, etwa das fehlende `network-online.target`, beschreibt
[unit/user-unit-limits.md](unit/user-unit-limits.md).

### podman/

Anleitung für rootless Podman als systemd User Unit (Quadlet) mit
Images/Volumes auf `/opt/local` und Pulls aus Nexus: was root vorbereiten
muss (subuid/subgid, Linger, Storage, SELinux, Registry, Firewall) und was
der Service-User selbst konfiguriert. Siehe [podman/podman.md](podman/podman.md).

### rabbitmq/

Erlang/OTP auf einer Build-VM als non-root bauen und als Tarball in Nexus
ablegen, RabbitMQ (Generic-Unix-Tarball) auf mehreren Runtime-VMs als
systemd User Unit betreiben, alles offline über Nexus. Siehe
[rabbitmq/readme.md](rabbitmq/readme.md) und die Nexus-Anforderungen in
[rabbitmq/requirements.md](rabbitmq/requirements.md).

### valkey/

Valkey (fertiger jammy-Build von download.valkey.io) über einen Nexus
Raw-Proxy laden und als systemd User Unit betreiben. Siehe
[valkey/readme.md](valkey/readme.md).

### postgres/

PostgreSQL aus den fertigen PGDG-RPMs für RHEL 9: Build-VM prüft die
Signatur und legt einen verschiebbaren Tarball in Nexus ab, die Runtime-VMs
entpacken ihn als User (ohne dnf) und betreiben ihn als systemd User Unit,
inklusive Anleitung für Minor- und Major-Upgrades. Siehe
[postgres/readme.md](postgres/readme.md).

### tekton/

Tekton-Pipelines auf UBI 9, die `postgres/build.sh` und
`rabbitmq/build-erlang.sh` ausführen und die Tarballs nach Nexus
hochladen (Ersatz für die Build-VM). Siehe
[tekton/readme.md](tekton/readme.md).

### valkeycluster/

Valkey im Cluster-Modus mit mehreren Instanzen pro VM
(`valkey-cluster@<port>` User Units), Primaries und Replicas über mehrere
VMs verteilt. Siehe [valkeycluster/readme.md](valkeycluster/readme.md).

### kind/

- **install-kind.sh** – Richtet einen kind-Cluster (Kubernetes IN Docker)
  mit Podman als Runtime ein. Prüft Voraussetzungen (Podman, cgroup v2),
  installiert kind/kubectl bei Bedarf und erstellt optional den Cluster aus
  `kind-cluster-config.yaml`. Fehlt kind, nimmt das Skript zuerst ein
  lokales `kind-linux-<arch>` in diesem Ordner und installiert es nur, wenn
  der Hash zu `kind.sha256` passt. Ohne lokales Binary lädt es kind und
  kubectl herunter und prüft sie gegen die Prüfsummen des jeweiligen
  Releases. Version und Download-Quelle lassen sich über `KIND_VERSION`,
  `KUBECTL_VERSION`, `KIND_BASE_URL` und `KUBECTL_BASE_URL` ändern, etwa für
  einen Nexus/Artifactory Raw-Proxy. Muss als root ausgeführt werden.
- **kind-cluster-config.yaml** – Cluster-Konfiguration mit
  Registry-Mirror-Einträgen (Nexus/Artifactory) für Docker Hub,
  registry.k8s.io und Quay. Wird nicht generiert, sondern manuell gepflegt.
- **kind.sha256** – SHA-256-Hashes der offiziellen kind-Binaries
  (amd64, arm64) für die Version in `KIND_VERSION`. Das Binary selbst liegt
  nicht im Repo. Für eine Offline-Installation lädt man es von
  `https://kind.sigs.k8s.io/dl/<version>/kind-linux-<arch>` und legt es in
  diesen Ordner.

### ansible/

`ansible-pull-ref.sh` prüft ein Git-Repo auf einen neuen Tag oder
Release-Branch und startet dann `ansible-pull` mit dem passenden Playbook.
Konfiguriert wird es über Umgebungsvariablen (`REPO_URL`, `PLAYBOOK`,
`MODE` u. a.). Die Einrichtung als systemd Timer samt Prüfung der
Commit-Signatur beschreibt [ansible/pull.md](ansible/pull.md).

### eMudhra-Sectigo/

Ansible-Playbook `blocked-certs.yml`, das die kompromittierten
Intermediate-CAs von eMudhra samt Cross-Signs durch Sectigo in den
installierten JDKs sperrt. Dazu die Prüfprogramme `CheckEmudhra.java` und
`CheckEmudhraOffline.java`, Sperrdateien für OpenSSL und Node.js in
`files/` und Testzertifikate in `testdata/`. Siehe
[eMudhra-Sectigo/readme.md](eMudhra-Sectigo/readme.md).

### hdfs/

Python-Tool `hdfs-acl` (uv-Projekt), das ACL-Metadaten aus HDFS in einer
SQLite-Datenbank sammelt, durchsucht und Rechte zwischen clientids
migriert. Dazu `test.sh` (Testdaten anlegen), `migrate.sh` (Migration auf
einem Docker-NameNode durchspielen) und Anleitungen zu einem einzelnen
Test-NameNode und zur Service Level Authorization. Siehe
[hdfs/hdfs.md](hdfs/hdfs.md), [hdfs/single.md](hdfs/single.md) und
[hdfs/hadoop-policy.md](hdfs/hadoop-policy.md).

### inventory/

Ansible-Playbook `java-ports.yml`, das auf allen Hosts die Java-Prozesse
mit ihren Listen-Ports einsammelt und daraus Prometheus-Scrape-Targets
erzeugt. `hosts.ini.example` ist das Beispiel-Inventory, das auch
`eMudhra-Sectigo/` nutzt. Siehe [inventory/readme.md](inventory/readme.md).

### nginx/

Nur Dokumentation: [nginx/cve.md](nginx/cve.md) beschreibt das
nginx-Sicherheitsupdate vom 14.10.2026 und zeigt, wie man mit `nginx -T`
und den RHEL-Errata prüft, ob ein Server betroffen ist.

## Voraussetzungen

- RHEL 9
- root-Rechte brauchen nur `scripts/create-ssh-user.sh`,
  `scripts/install-podman.sh`, `kind/install-kind.sh` und
  `rabbitmq/install-build-deps.sh`; sie brechen ohne root ab.
  `scripts/show-journal-errors.sh` braucht Lesezugriff auf das
  System-Journal (root oder Gruppe `adm`/`systemd-journal`).
- Als normaler User laufen `scripts/manage-user-units.sh` (gegen
  `systemctl --user`) und die Installer für PostgreSQL, RabbitMQ und Valkey
  (`postgres/build.sh`, `postgres/install.sh`, `rabbitmq/build-erlang.sh`,
  `rabbitmq/prepare-runtime.sh`, `rabbitmq/install-rabbitmq.sh`,
  `valkey/install-valkey.sh`, `valkeycluster/install-valkeycluster.sh`).
  Diese Installer brechen unter root ab.

## Nutzung

```bash
# 1. SSH-User anlegen
sudo scripts/create-ssh-user.sh

# 2. Podman installieren und konfigurieren
sudo scripts/install-podman.sh

# 3. kind-Cluster mit Podman-Provider aufsetzen
sudo kind/install-kind.sh

# 4. User Units verwalten (start/stop/restart)
scripts/manage-user-units.sh

# 5. Journal nach Fehlern durchsuchen
scripts/show-journal-errors.sh
```

## Lizenz

MIT, siehe [LICENSE](LICENSE).
