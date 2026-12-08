# Offene Punkte: Tasmota Management Tool

Stand: 08.12.2026. Abgeleitet aus der Entwicklung, dem Test und den
Deployments der Berry-Torsteuerung. Diese Liste beschreibt zukünftige
Erweiterungen, keine bereits zugesagten Sicherheitsgarantien.

**Sicherheit:** Lokale Tests und Geräteaktionen müssen getrennt bleiben.
Uploads, Codeausführung auf Geräten, Relaisaktionen und Neustarts benötigen
weiterhin passende Berechtigungen und ausdrückliche Freigaben. Ein Software-
Status oder Relais-`OFF` beweist keine physische Trennung. Bei Toren und
anderen Aktoren sind zusätzliche Sicherheitsprüfungen erforderlich.

## P1 – Lokale Berry-Entwicklung und Tests

- [ ] **Berry-Laufzeit in TM-Projekten unterstützen.** Eine passende
  `berry.exe` projektbezogen auswählen, ihre Herkunft und Version anzeigen
  und die Einrichtung dokumentieren. Bereitstellung oder Build samt
  Lizenz, Architektur und Kompatibilität zum jeweiligen Tasmota-Berry-Stand
  klären; keine Gleichsetzung einer generischen Berry-CLI mit der Firmware.
- [ ] **Lokale Tests ohne wiederholte Einzelbestätigung ermöglichen.**
  Ein explizit konfiguriertes Testprofil mit festgelegten Projektpfaden,
  Interpreter und Tests bereitstellen. Test- und Kompilierbefehle nur lokal
  ausführen, ohne Gerät oder echte Aktoren; Plattform- und Laufzeitfreigaben
  respektieren, nicht umgehen. Isolation von Netzwerk, Dateisystem und
  Subprozessen technisch absichern und ihre Grenzen dokumentieren. Nicht
  vertrauenswürdige Tests dürfen nicht automatisch ausgeführt werden.
- [ ] **Tasmota-Testumgebung bereitstellen.** Stubs für benötigte Berry-
  APIs und Webserver anbieten, inklusive Fehlerfällen, Zeitsteuerung und
  simulierten GPIO-/MQTT-Zuständen. Testergebnisse müssen klar zwischen
  Simulation und auf echter Firmware geprüften Funktionen unterscheiden.
- [ ] **Projektbasierter Testlauf.** Arbeitsverzeichnis, Modulpfade,
  Testdateien und Timeouts konfigurieren; Zusammenfassung, Ausgaben und
  Exit-Code zuverlässig bereitstellen. Gezielt einzelne Tests oder eine
  Suite ausführen; Schreibzugriffe außerhalb des Testbereichs verhindern.
- [ ] **Kompilierung und Diagnose verbessern.** Syntax- und Kompilierfehler
  mit Datei, Zeile und Ursache anzeigen; benötigte globale Symbole und
  Module berücksichtigen. Grenzen der lokalen Laufzeit sowie Abweichungen
  zum Gerätespeicher und zur Firmware deutlich ausweisen.

## P1 – Gerätezugriffe vollständig über TM

- [ ] **Fehlende lesende MCP-Funktionen ergänzen.** Strukturierte Status-,
  Relais-, GPIO-, Firmware-, UFS-, Berry-Speicher- und Neustartinformationen
  sowie ausgewählte Web-Statusabfragen anbieten. Dadurch sollen für normale
  Diagnose keine selbstgebauten direkten HTTP-Zugriffe nötig sein. Read-only-
  Endpunkte anhand ihrer tatsächlichen Seiteneffekte prüfen; sensible
  Antwortfelder standardmäßig nicht ausgeben.
- [ ] **Verlässliche Fehler und Diagnose.** HTTP-, Transport-, Tasmota- und
  Berry-Fehler getrennt und strukturiert zurückgeben. Insbesondere darf ein
  HTTP-/MCP-Erfolg mit einem Berry-`Br`-Fehler nicht als erfolgreiche
  Kompilierung oder Ausführung gelten. Unvollständige Antworten und
  Timeouts explizit melden.
- [ ] **Konsolen- und Laufzeitdiagnose erweitern.** Zeitlich eingegrenzte
  Protokolle, Filter, Fortsetzungspunkte und Hinweise auf mögliche
  Ringpufferverluste bereitstellen. Speicherfehler, Tracebacks, BootCount,
  RestartReason sowie Heap- und Berry-Speicherwerte korrelieren; eine
  Korrelation nicht als bewiesene Absturzursache ausgeben.
- [ ] **API und MCP-Aufrufe vereinfachen.** Geräte-ID eindeutig beibehalten;
  lokale Windows-Pfade und UFS-Zielpfade getrennt dokumentieren, Eingaben
  vorab validieren und konkrete Fehlermeldungen liefern. Große oder binäre
  Dateien ohne manuelles Kopieren in einen Upload-Staging-Ordner verarbeiten,
  ohne die Beschränkung auf ausdrücklich freigegebene lokale Wurzeln
  aufzuweichen.

## P1 – Sicheres Deployment und Wiederherstellung

- [ ] **Projekt-Deployment als geführten Workflow anbieten.** Vorher
  Zielgerät, Firmware, lokale und entfernte Dateien, Änderungen,
  erforderliche Neustarts und Risiken anzeigen; eine Vorschau ohne
  Geräteänderungen anbieten. Übertragung, Aktivierung und Tests getrennt
  freigeben. Gespeicherte Betriebsarten und Konfigurationen nicht still
  ändern.
- [ ] **Backup, Vergleich und Wiederherstellung integrieren.** Vor
  Überschreiben betroffene Dateien einschließlich Bootloader und ausdrücklich
  ausgewählter Konfigurationen sichern, Integrität prüfen und Konflikte bei
  zwischenzeitlichen Änderungen erkennen. Backup-Verzeichnis, sensible
  Inhalte, Aufbewahrung und Zugriffsschutz klar behandeln. Rollback nur nach
  Freigabe und mit verifiziertem Ergebnis anbieten; bei Unterbrechung oder
  Konflikt keine erfolgreiche Wiederherstellung behaupten.
- [ ] **Mehrdatei-Deployment robust machen.** Reihenfolge und Abhängigkeiten
  festlegen, jedes Ziel byteweise rücklesen, Teilerfolge und unbekannten
  Zustand nach Abbruch melden. Wiederaufnahme oder Rollback nachvollziehbar
  gestalten; keinen atomaren Gesamtvorgang versprechen, solange das Gerät
  diesen nicht unterstützt.
- [ ] **Wartungsmodus für knappen Speicher prüfen.** Bei Bedarf eine
  kontrollierte Kompilierung im Wartungsmodus mit Sicherung und Prüfung des
  ursprünglichen Bootloaders ermöglichen. Neustarts und mögliche Aktivierung
  gespeicherter Betriebsarten gesondert bestätigen; nach jedem Schritt
  Erreichbarkeit, Ladefehler und Zustand prüfen. Unterbrechung und
  Wiederherstellung vorab testen.
- [ ] **UFS-Zugriffe geräteweit koordinieren.** Gerätespezifische,
  prozessübergreifende Sperren für TM-Instanzen prüfen und Uploads
  serialisieren. Der Tasmota-Uploadordner ist geräteweit: fremde Clients
  lassen sich durch eine lokale Sperre allein nicht kontrollieren; Konflikte
  erkennen bzw. davor warnen.
- [ ] **Vorhandene File-Upload-Erweiterung bewerten.** Das separate
  `file_upload_mcp.py` ist laut README experimentell und nicht im
  Manager-MCP registriert. Backup-, Batch- und Restore-Funktionen gegen den
  aktuellen Client und das Mehrgerätemodell testen und anschließend gezielt
  integrieren oder ersetzen; keine ungeprüfte Produktionsreife annehmen.

## P2 – Tasmota-App-Pakete (`.tapp`)

- [ ] **Paketformat und Firmware-Kompatibilität klären.** Tasmota-Versionen,
  unterstützte ZIP-Varianten, Einstiegspunkt, Ressourcen, Pfade,
  Größenbeschränkungen, Abhängigkeiten und Aktivierungsverhalten anhand
  offizieller Implementierung und Geräteversion ermitteln. Die Unterstützung
  darf nicht aus einer Dateiendung allein abgeleitet werden.
- [ ] **Aus Berry-Projekten `.tapp` erstellen.** Dateien und Ressourcen über
  ein überprüfbares Projektmanifest auswählen, Einstiegspunkt und
  Abhängigkeiten validieren und ein reproduzierbares Paket erzeugen. Keine
  Zugangsdaten, Backups oder lokalen Konfigurationen automatisch einpacken.
  Beispielarchive mit der unterstützten Firmware testen.
- [ ] **Paket prüfen und deployen.** Paketinhalt, Zielpfad, Version,
  bestehende Installation und Autostartwirkungen vorab anzeigen; Upload
  rücklesen und Aktivierung/Neustart gesondert bestätigen. Update,
  Deaktivierung und Wiederherstellung nach Fehlern untersuchen und testen.
  Die Migration bestehender `autoexec.be`-Projekte darf deren Startverhalten
  nicht unbemerkt verändern.

## P2 – Integration, Tests und Benutzerführung

- [ ] **MCP-Testabdeckung erweitern.** Geräteprofile, Berechtigungen,
  Path-Traversal, Unterverzeichnisse, große/binäre Dateien, parallele
  Zugriffe, Abbrüche, Rollback und Fehlerantworten mit Mocks und isolierten
  Integrationstests abdecken. Gerätetests getrennt kennzeichnen und nur nach
  ausdrücklicher Freigabe durchführen.
- [ ] **Sichere Protokollierung und Datenschutz prüfen.** Keine Zugangsdaten,
  Standortdaten, Authorization-Header oder Dateiinhalte unabsichtlich in
  Logs, Backups oder Fehlermeldungen veröffentlichen. Raw-Logging bleibt
  explizit; Redaction, Zugriffsschutz und Aufbewahrung testen.
- [ ] **GUI und MCP-Dokumentation angleichen.** Verfügbarkeit,
  Berechtigungen, lokale Testprofile, Deployment-Schritte, Fehler und
  Wiederherstellung in GUI und Dokumentation verständlich darstellen.
  Änderungen am MCP-Server und erforderliche Client-Neuverbindungen erklären.
- [ ] **Versions- und Kompatibilitätsprüfung für Projekte unterstützen.**
  Zusammengehörige Backend-/Webdateien und Firmware-Anforderungen im
  Deployment-Plan ausweisen. Verhalten bei gemischten Versionen und
  Browser-/Service-Worker-Caches prüfen, ohne während laufender
  sicherheitskritischer Aktionen blind neu zu laden.

## Referenzen und Ausgangslage

- [TM-README](./README.md): bestehende MCP-Funktionen, Gerätefreigaben,
  experimenteller Upload-MCP und UFS-Einschränkungen.
- [MCP-Werkzeuge](./tasmota_management_tool/tasmota_mcp.py) und
  [Tasmota-Client](./tasmota_management_tool/tasmota_client.py):
  derzeitige Geräte- und Dateifunktionen.
- [Tasmota: Berry](https://tasmota.github.io/docs/Berry/): Unterschiede
  zwischen generischer Berry-Laufzeit und Tasmota-Integration.
- [Tasmota-App-Lader, Quellstand](https://github.com/arendst/Tasmota/blob/6e24d2e6b48c512ec05c89fb59c1129f9ad44750/lib/libesp32/berry_tasmota/src/embedded/tapp.be)
  und [Paketbeispiel](https://github.com/arendst/Tasmota/blob/6e24d2e6b48c512ec05c89fb59c1129f9ad44750/tasmota/berry/gpio_viewer/autoexec.be):
  Ausgangspunkte für die `.tapp`-Untersuchung; die Eignung für die jeweilige
  Zielfirmware ist separat zu prüfen.
