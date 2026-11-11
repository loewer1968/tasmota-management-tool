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
- Factory-Firmware über USB flashen, mit Fortschritt und Live-Log
- Tasmota-Konfigurationsbackup über HTTP wiederherstellen
- Serielle USB-Konsole und Netzwerk-Konsole mit IP-Adresse oder DNS-Namen, Befehlsverlauf und Live-Log

Für Netzwerkzugriff muss der Tasmota-Webserver erreichbar sein. Netzwerkbefehle verwenden Tasmotas HTTP-API; HTTP überträgt Daten unverschlüsselt.

Berry-Quelltexte sind üblicherweise nicht im Gerätebackup enthalten und können separat geöffnet werden. Tasmota Berry wird auf ESP32 unterstützt, nicht auf ESP8266.

Bei USB-Firmwareupdates ein zum Gerät passendes Factory-Image verwenden. Ein vollständiges Löschen des Flashs entfernt Geräteeinstellungen und Dateien.

## Lokale Dateien und Datenschutz

Gerätebackups, Firmwaredateien, Befehlsverlauf und Logs sind lokale Nutzerdaten. Sie sind in `.gitignore` eingetragen und gehören nicht in ein öffentliches Repository. Vor jedem Commit bitte `git status` prüfen.

Das Projekt enthält derzeit keine Lizenzdatei. Vor einer öffentlichen Veröffentlichung muss eine passende Lizenz gewählt und ergänzt werden; bis dahin ist keine Wiederverwendung durch Dritte lizenziert.
