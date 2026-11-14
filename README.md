# Tasmota Management Tool

Windows-Desktopprogramm zum Anzeigen und Durchsuchen von Tasmota-Backups, Betrachten von Rules und Scripts, Wiederherstellen einer Konfiguration sowie Verwalten eines Geräts per USB oder Netzwerk.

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

Der Berry-Dateimanager öffnet sich über «Berry-Dateimanager…». Wähle einen lokalen Ordner mit den zu synchronisierenden Dateien, gib die Geräte-IP und gegebenenfalls das Tasmota-Webpasswort ein und starte den Vergleich. Erst «Unterschiede hochladen…» zeigt die betroffenen Dateien und verlangt eine Bestätigung; vorhandene gleichnamige Geräte-Dateien werden dabei überschrieben. Die eingebaute Tasmota-Konsole unterstützt Befehle und einen Neustart mit eigener Bestätigung. Die erste Version vergleicht Dateien im Ordner selbst, nicht in Unterordnern. Sie benötigt Tasmota-UFS und die Tasmota-Web-API. HTTP überträgt Anmeldedaten unverschlüsselt; nur in einem vertrauenswürdigen LAN verwenden.

Der Berry-Monitor wird als eigenständiges lokales Git-Projekt unter `tasmota-lan-monitor` gepflegt. `monitors.yaml` dort ist nur ein Dummy-Beispiel. Für Uploads mit dem Manager eine lokale Arbeitskopie der `.be`-Dateien im ignorierten Ordner `lan-monitor-berry` verwenden und dort eine eigene `monitors.yaml` mit den tatsächlichen Zielen ablegen. Geräteadressen gehören nicht in das Beispielprojekt.

Für Netzwerkzugriff muss der Tasmota-Webserver erreichbar sein. Netzwerkbefehle verwenden Tasmotas HTTP-API; HTTP überträgt Daten unverschlüsselt.

Berry-Quelltexte sind üblicherweise nicht im Gerätebackup enthalten und können separat geöffnet werden. Tasmota Berry wird auf ESP32 unterstützt, nicht auf ESP8266.

## Tasmota Berry MCP für Codex

Der optionale lokale MCP-Server wird direkt im Tasmota Manager gestartet und gestoppt. Codex verbindet sich über `http://127.0.0.1:8765/mcp`. Der Server verbindet sich mit dem Tasmota-Gerät aus den Feldern der Netzwerk-Konsole und kann Status und UFS-Dateiliste lesen, Gerätedateien auslesen, Dateien aus `lan-monitor-berry` hochladen und verifizieren, Berry-Code ausführen, die HTTP-Konsole lesen sowie Berry- oder Geräte-Neustarts auslösen. Upload, Berry-Ausführung und Neustarts verlangen jeweils ein zusätzliches Bestätigungsargument.

Voraussetzungen: Python 3.11 oder neuer und Codex mit MCP-Unterstützung. Im Projektordner installieren:

```powershell
py -3.13 -m pip install -e ".[mcp]"
```

Den folgenden Block in die benutzerspezifische Codex-Konfiguration `~/.codex/config.toml` übernehmen:

```toml
[mcp_servers.tasmota_berry]
url = "http://127.0.0.1:8765/mcp"
```

Im Manager auf dem Tab «Serielle Konsole» Host, HTTP-Port, Benutzer und Passwort für Tasmota eintragen. Danach «MCP starten» klicken; die Statuszeile zeigt den lokalen Endpunkt. Starte Codex nach dem MCP-Server, damit es sich direkt verbinden kann. «MCP stoppen» beendet den Dienst; beim Schließen des Managers wird er ebenfalls beendet. «MCP-Aufruflog…» öffnet das Live-Protokoll mit MCP-Anfragen und -Antworten. Das lokale Log enthält auch Berry-Code und Dateiinhalte und kann sensible Daten enthalten. Das konfigurierte Web-Passwort und offensichtlich benannte Passwort-, Secret- und Token-Felder werden maskiert; eine vollständige Erkennung von Geheimnissen ist nicht gewährleistet.

Für den Copilot-Agenten in VS Code kann der laufende Manager über eine `.mcp.json` im Arbeitsbereich eingebunden werden:

```json
{"mcpServers":{"tasmotaManager":{"type":"http","url":"http://127.0.0.1:8765/mcp","tools":["*"]}}}
```

Der Manager muss dafür laufen und sein MCP-Server gestartet sein. Nach dem Hinzufügen gegebenenfalls eine neue Copilot-Sitzung öffnen und die Tools freigeben.

Der Server nutzt HTTP und sollte nur in einem vertrauenswürdigen LAN mit dem Tasmota-Webserver verwendet werden. `ufs_upload` kann eine gleichnamige Gerätedatei überschreiben; `berry_run` führt echten Code auf dem ESP32 aus. Beide Tools und Neustarts laufen nur mit gesetzter Bestätigung.

`ufs_list` zeigt mit `include_hidden=true` auch versteckte Systemdateien. `ufs_read_base64` liest auch binäre UFS-Dateien. `ufs_delete` löscht nur eine explizit benannte Datei, erfordert `confirm=true` und prüft anschließend, ob sie entfernt wurde. Vor dem Löschen eine vollständige Sicherung erstellen; versteckte Einstellungsdateien nicht ohne ausdrückliche Bestätigung entfernen.

Bei USB-Firmwareupdates ein zum Gerät passendes Factory-Image verwenden. Ein vollständiges Löschen des Flashs entfernt Geräteeinstellungen und Dateien.

## Lokale Dateien und Datenschutz

Gerätebackups, Firmwaredateien, Befehlsverlauf und Logs sind lokale Nutzerdaten. Sie sind in `.gitignore` eingetragen und gehören nicht in ein öffentliches Repository. Vor jedem Commit bitte `git status` prüfen.

Der Quellcode dieses Projekts steht unter der MIT-Lizenz. Siehe [LICENSE](LICENSE).
