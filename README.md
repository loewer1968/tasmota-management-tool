# Tasmota Management Tool

Windows-Desktopprogramm zum Anzeigen und Durchsuchen von Tasmota-Backups, Betrachten von Rules und Scripts, Wiederherstellen einer Konfiguration sowie Verwalten mehrerer Geräte per USB, Netzwerk und MCP.

## Voraussetzungen

- Windows 10/11
- Python 3.10 oder neuer mit Tcl/Tk (bei python.org-Installationen ist Tkinter normalerweise enthalten)
- Für die jeweilige Funktion optionale Pakete: `pyserial` für USB-Konsole, `esptool` zum Flashen und `decode-config` zum Lesen/Wiederherstellen von `.dmp`- und `.bin`-Backups

## Installation und Start

Im Projektordner in CMD oder PowerShell:

```cmd
py -3.13 -m pip install -e ".[all]"
py -3.13 -m tasmota_management_tool
```

Alternativ einzelne Funktionspakete installieren, zum Beispiel `py -3.13 -m pip install -e ".[backup,serial]"`. Für reine JSON-Backups wird kein zusätzliches Paket benötigt.

## Funktionen

- JSON-, `.dmp`- und `.bin`-Konfigurationsbackups anzeigen und durchsuchen
- Geräteinformationen und erkannte GPIO-Belegungen anzeigen
- Tasmota Rules, klassisches Tasmota-Script und externe Berry-Dateien betrachten
- Berry-Dateimanager mit lokalem Editor, Dateivergleich und bestätigtem Upload ins Tasmota-UFS
- Optionaler lokaler MCP-Server zum Lesen und Testen von Tasmota-Berry-Dateien direkt aus Codex
- Factory-Firmware über USB flashen, mit Fortschritt und Live-Log
- Tasmota-Konfigurationsbackup über HTTP wiederherstellen
- Serielle USB-Konsole und Netzwerk-Konsole mit IP-Adresse oder DNS-Namen, Befehlsverlauf und Live-Log
- MAC-Adressen und WLAN-/Ethernet-IP des aktuellen Hosts in der Netzwerk-Konsole anzeigen; die ESP-Chip-ID identifiziert die Gerätezeile
- Mehrere Tasmota-Profile verwalten und einzeln für MCP, Read-Tools und Write-Tools freigeben
- Lokalen MCP-Server starten/stoppen und MCP-Aufrufe in einer gruppierten Live-Tabelle untersuchen

Im Tab «Serielle Konsole» durchsucht das Suchfeld das USB- und Netzwerk-Log zeilenweise und ohne Beachtung der Groß-/Kleinschreibung. «Regex» aktiviert reguläre Ausdrücke, «Treffer markieren» hebt Fundstellen hervor und «Nur Treffer» blendet andere Zeilen aus, ohne sie zu löschen. «Autoscroll» lässt sich abschalten. Ein ungültiger regulärer Ausdruck wird angezeigt und der Filter ausgesetzt. Die Netzwerk-Konsole versucht bei Timeouts und Netzwerkfehlern automatisch erneut zu verbinden; «Trennen» beendet auch die Wiederholungsversuche. HTTP-Fehler werden angezeigt und nicht automatisch wiederholt, gesendete Befehle ebenfalls nicht.

Der Berry-Dateimanager öffnet sich über «Berry-Dateimanager…». Wähle einen lokalen Ordner mit den zu synchronisierenden Dateien, gib die Geräte-IP und gegebenenfalls das Tasmota-Webpasswort ein und starte den Vergleich. Erst «Unterschiede hochladen…» zeigt die betroffenen Dateien und verlangt eine Bestätigung; vorhandene gleichnamige Geräte-Dateien werden dabei überschrieben. Die eingebaute Tasmota-Konsole unterstützt Befehle und einen Neustart mit eigener Bestätigung. Die erste Version vergleicht Dateien im Ordner selbst, nicht in Unterordnern. Sie benötigt Tasmota-UFS und die Tasmota-Web-API. HTTP überträgt Anmeldedaten unverschlüsselt; nur in einem vertrauenswürdigen LAN verwenden.

Der Berry-Monitor wird als eigenständiges lokales Git-Projekt unter `tasmota-lan-monitor` gepflegt. `monitors.yaml` dort ist nur ein Dummy-Beispiel. Für Uploads mit dem Manager eine lokale Arbeitskopie der `.be`-Dateien im ignorierten Ordner `lan-monitor-berry` verwenden und dort eine eigene `monitors.yaml` mit den tatsächlichen Zielen ablegen. Geräteadressen gehören nicht in das Beispielprojekt.

Für Netzwerkzugriff muss der Tasmota-Webserver erreichbar sein. Netzwerkbefehle verwenden Tasmotas HTTP-API; HTTP überträgt Daten unverschlüsselt.

Tasmota-Geräte können im Tab **Tasmota-Geräte** hinzugefügt werden. **Netzwerk scannen** prüft `192.168.168.1` bis `.255` auf Tasmota-Webserver und ergänzt neue Treffer inaktiv. Hardware-Typ und Firmwareversion werden aus `Status 0` ausgelesen; Modul-, Template- und GPIO-Antworten ergänzen eine Setup-Zusammenfassung. Bereits bekannte Geräte behalten Kommentar und Freigaben. Ein inaktives Profil muss erst aktiviert werden. Danach kann der MCP-Zugriff separat gestartet werden. Die Geräteliste lässt sich durch Klick auf jeden Spaltenkopf auf- und absteigend sortieren. Das Globus-Symbol in der Host-Spalte öffnet die Tasmota-Weboberfläche. Kommentare lassen sich per Doppelklick auf die Kommentarzelle oder über das Rechtsklick-Menü bearbeiten. **Bearbeiten** und **Entfernen** stehen ebenfalls im Rechtsklick-Menü bereit. Profile werden in der lokalen Datei `mcptsmota.conf` gespeichert und beim Programmstart geladen. Web-Passwörter werden mit dem Betriebssystem-Credential-Store über `keyring` gespeichert und stehen nicht im Klartext in der Konfigurationsdatei. `.conf`-Datei und MCP-Logs werden von Git ausgeschlossen. Read- und Write-Tools müssen pro Profil freigegeben werden. Schreibende Werkzeuge benötigen weiterhin ihre jeweilige Aktionsbestätigung.

Die MCP-Aufruflog-Ansicht gruppiert jeden Aufruf mit **Senden**- und **Empfangen**-Zeilen. Raw-Aufzeichnung ist standardmäßig ausgeschaltet und kann in der Logansicht aktiviert werden. Zugangsdaten werden aus Raw-Daten redigiert; protokollierte Berry- und Geräteinhalte können bei aktivierter Aufzeichnung trotzdem vertraulich sein.

Berry-Quelltexte sind üblicherweise nicht im Gerätebackup enthalten und können separat geöffnet werden. Tasmota Berry wird auf ESP32 unterstützt, nicht auf ESP8266.

## Tasmota Berry MCP für Codex

Der lokale Multi-Device-MCP-Server wird direkt im Tasmota Manager gestartet und gestoppt. Codex verbindet sich über `http://127.0.0.1:8765/mcp`. `tasmota_network_scan` scannt denselben Bereich wie die GUI und speichert neue Geräte inaktiv mit Hardware-Typ und Firmwareversion. `tasmota_device_set_active` kann ein Profil aktivieren oder deaktivieren; Aktivieren verlangt eine ausdrückliche Bestätigung. Geräteprofile werden in `mcptsmota.conf` gespeichert. Status-, UFS-, Berry- und Konsolen-Werkzeuge verlangen die `device_id`; es gibt keinen stillen Wechsel auf ein anderes Gerät. Ein Profil muss aktiv, MCP-gestartet und für Read- oder Write-Tools freigegeben sein. Schreibende Werkzeuge verlangen zusätzlich ihre jeweilige Aktionsbestätigung.

Voraussetzungen: Python 3.11 oder neuer und Codex mit MCP-Unterstützung. Im Projektordner installieren:

```powershell
py -3.13 -m pip install -e ".[mcp]"
```

Den folgenden Block in die benutzerspezifische Codex-Konfiguration `~/.codex/config.toml` übernehmen:

```toml
[mcp_servers.tasmota_berry]
url = "http://127.0.0.1:8765/mcp"
```

Für den Copilot-Agenten in VS Code kann der laufende Manager über eine `.mcp.json` im Arbeitsbereich eingebunden werden:

```json
{"mcpServers":{"tasmotaManager":{"type":"http","url":"http://127.0.0.1:8765/mcp","tools":["*"]}}}
```

Der Manager muss dafür laufen und sein MCP-Server gestartet sein. Nach dem Hinzufügen gegebenenfalls eine neue Copilot-Sitzung öffnen und die Tools freigeben.

Profile lassen sich auch über `tasmota_device_add` und weitere Verwaltungswerkzeuge des MCP-Servers hinzufügen, auflisten und steuern. Das Add-Tool speichert keine Zugangsdaten; ein Passwort wird im lokalen Viewer über den Credential-Store hinterlegt. Nach dem Hinzufügen im MCP erscheint das Profil automatisch im Viewer. Starte Codex, nachdem der MCP-Server läuft. Beim Schließen des Managers wird der Server beendet. **MCP-Aufruflog…** zeigt Aufrufe gruppiert mit Senden-/Empfangen-Details. Raw-Daten werden nur nach ausdrücklicher Aktivierung aufgezeichnet.

Das Passwort kann im Dialog zum Hinzufügen oder Bearbeiten eines Profils eingegeben werden. Beim Bearbeiten erhält ein leeres Passwortfeld das gespeicherte Passwort; zum Entfernen die entsprechende Checkbox wählen.

**Umstellung:** Bisherige Einzelgeräte-Aufrufe müssen um die `device_id` aus `tasmota_device_list` ergänzt werden. Das separate Modul `file_upload_mcp.py` ist experimentell und nicht im Manager-MCP registriert; für bestätigte Uploads das reguläre `ufs_upload` verwenden.

Der Server nutzt HTTP und sollte nur in einem vertrauenswürdigen LAN mit dem Tasmota-Webserver verwendet werden. `ufs_upload` kann eine gleichnamige Gerätedatei überschreiben; `berry_run` führt echten Code auf dem ESP32 aus. Diese Werkzeuge und Neustarts laufen nur mit gesetzter Bestätigung. `ufs_list` zeigt mit `include_hidden=true` auch versteckte Systemdateien. `ufs_read_base64` liest binäre UFS-Dateien. `ufs_delete` löscht eine explizit benannte Datei, erfordert `confirm=true` und prüft anschließend die Entfernung. Vor dem Löschen eine vollständige Sicherung erstellen; versteckte Einstellungsdateien nur nach ausdrücklicher Bestätigung entfernen.

### UFS-Unterverzeichnisse

Diese Erweiterung wurde noch nicht praktisch getestet.

Die folgenden MCP-Werkzeuge unterstützen UFS-Pfade, beispielsweise:

- `ufs_list(device_id, directory="/tor", include_hidden=true)` listet ein vorhandenes Verzeichnis.
- `ufs_mkdir(device_id, directory="/tor/assets", confirm=true)` legt fehlende Verzeichnisse schrittweise an. Dafür sind Schreibfreigabe und eine ESP32-Firmware mit Berry und dem `path`-Modul erforderlich.
- `ufs_upload(device_id, local_filename="tor.be", remote_path="/tor/tor.be", confirm_overwrite=true)` lädt aus dem lokalen Berry-Verzeichnis des Geräteprofils hoch und prüft den Inhalt durch Rücklesen. Das Zielverzeichnis muss bereits existieren.
- `ufs_read`, `ufs_read_base64`, `ufs_delete` und `berry_load` akzeptieren ebenfalls Pfade wie `/tor/tor.be`. `local_berry_files(device_id, directory="unterordner")` listet ein lokales Unterverzeichnis des Geräteprofils.

Lokale Dateien müssen innerhalb des im Geräteprofil konfigurierten Berry-Verzeichnisses liegen. Pro Pfadsegment sind bis zu 31 ASCII-Zeichen (`A-Z`, `a-z`, `0-9`, `.`, `_`, `-`) zulässig; der vollständige UFS-Pfad darf höchstens 48 Bytes lang sein. `.` und `..` sind nicht zulässig. Die bestehende Nutzung ohne Pfad und `remote_path` verwendet weiterhin das UFS-Hauptverzeichnis.

**Wichtig:** Tasmota hält das Upload-Ziel geräteweit vor. Während eines Uploads dürfen keine anderen Clients oder der Berry-Dateimanager gleichzeitig auf das Dateisystem desselben Geräts zugreifen; eine Sperre im MCP schützt nur Aufrufe derselben Client-Sitzung. Ein fehlgeschlagener Upload kann bereits Dateien verändert haben. Vor Überschreiben geeignete Backups erstellen. Änderungen am MCP erfordern einen Neustart des MCP-Servers und gegebenenfalls eine neue Copilot-Sitzung.

Bei USB-Firmwareupdates ein zum Gerät passendes Factory-Image verwenden. Ein vollständiges Löschen des Flashs entfernt Geräteeinstellungen und Dateien.

## Lokale Dateien und Datenschutz

Gerätebackups, Firmwaredateien, Befehlsverlauf und Logs sind lokale Nutzerdaten. Sie sind in `.gitignore` eingetragen und gehören nicht in ein öffentliches Repository. Vor jedem Commit bitte `git status` prüfen.

Der Quellcode dieses Projekts steht unter der MIT-Lizenz. Siehe [LICENSE](LICENSE).
