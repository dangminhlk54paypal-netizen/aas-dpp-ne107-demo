# Dynamischer Digitaler Produktpass: NE107-Diagnose in der Verwaltungsschale (AAS)

Kleiner Demonstrator: Ein simulierter Radar-Füllstandsensor meldet Diagnosen und Prozesswerte als Ereignisse (MQTT).
Ein Updater schreibt sie in eine **Asset Administration Shell**, verdichtet die Diagnosen zu einem **NE107-Status**
und meldet Statuswechsel über ein `BasicEventElement` weiter. Eine kleine REST-API (Teilmenge der AAS-API, Part 2)
liefert die Verwaltungsschale und einen **Digitalen Produktpass mit Sichten je Rolle**.

Fragestellung dahinter: Wie bleiben dynamische Zustandsinformationen im DPP aktuell – und was kostet das?

> Alle Geräte, Hersteller und Diagnosecodes sind frei erfunden. Nameplate und Carbon Footprint sind vereinfacht an
> die IDTA-Templates angelehnt, das Submodel `DiagnosticState` ist ein eigener Vorschlag.

## Architektur

```
 Simuliertes Gerät                  Digital Twin                          Nutzer
┌──────────────────┐  MQTT     ┌───────────────────────────┐   HTTP   ┌──────────────────┐
│ Diagnosen        │ devices/  │ TwinUpdater               │  /dpp    │ Betreiber,       │
│ (raised/cleared) ├──────────►│  - JSON-Schema-Prüfung     ├─────────►│ Service,         │
│ Prozesswerte     │ +/events  │  - Duplikate, Reihenfolge  │ /submod. │ Öffentlichkeit   │
│ (Deadband)       │           │  - NE107-Verdichtung       │          └──────────────────┘
└──────────────────┘           │  - AAS (BaSyx Python SDK)  │   MQTT   ┌──────────────────┐
                               │                           ├─────────►│ Leitsystem,      │
                               └───────────────────────────┘ aas/...  │ Asset Management │
                                                StatusChanged          └──────────────────┘
```

## Verwaltungsschale

| Submodel | Art | Inhalt |
|---|---|---|
| `Nameplate` | statisch | Hersteller, Produktbezeichnung, Seriennummer, Baujahr (nach IDTA 02006, vereinfacht) |
| `CarbonFootprint` | statisch | PCF in kg CO₂e, Methode, Lebenszyklusphase (nach IDTA 02023, vereinfacht) |
| `DiagnosticState` | **dynamisch** | `DeviceStatus` (NE107: OK/F/C/S/M), `StatusText`, `ActiveDiagnostics` (Code, Kategorie, Meldung, **Ursache**, **Abhilfe**, Quelle, seit), `History` (max. 50), `LastUpdate`, Event `StatusChanged` |
| `OperationalData` | **dynamisch** | Füllstand, Signalqualität, Elektroniktemperatur, `LastUpdate` |

**NE107-Verdichtung:** Sind mehrere Diagnosen aktiv, gilt die Kategorie mit der höchsten Priorität: F > C > S > M > OK.
Der Diagnosekatalog ([data/diagnostic_catalog.json](data/diagnostic_catalog.json)) ordnet jedem Code Kategorie,
Ursache, Abhilfe und Quelle zu (Selbsttest, Monitoring, Verifikation, Benutzer) – analog zu Heartbeat-artigen Gerätediagnosen.

**Robustheit des Updaters:**
- Jedes Ereignis wird gegen [schemas/device_event.schema.json](schemas/device_event.schema.json) geprüft.
- Doppelte Ereignisse (MQTT QoS 1 kann doppelt zustellen) werden über die `eventId` erkannt.
- Ältere Ereignisse zu einem Code werden verworfen, damit ein verspätetes „raised“ kein neueres „cleared“ überschreibt.
- Eine Nachricht auf `aas/<Gerät>/DiagnosticState/StatusChanged` geht nur raus, wenn sich der NE107-Status ändert.

**DPP-Sichten** (`/dpp/{aasId}?role=...`):

| Rolle | sieht |
|---|---|
| `public` | Typenschild, CO₂-Fußabdruck |
| `operator` | + NE107-Status, aktive Diagnosen mit Meldung und Abhilfe, Prozesswerte |
| `service` | + Ursache, Diagnosequelle, Verlauf |

## Ergebnisse: Event vs. Polling

`python -m dppdemo.compare` (simulierte Zeit, deterministisch, Szenario [data/scenario_buildup.json](data/scenario_buildup.json)):
eine Stunde mit wachsendem Ansatz an der Antenne, Verifikation (40 s), kurzem Echoverlust durch Schaum (25 s),
Reinigung und einer kurzen Simulation (4 s).

**A. NE107-Status**

| Variante | Nachrichten | Zeit mit falschem Status | Ø Verzögerung | max. Verzögerung | verpasste Zustände |
|---|---:|---:|---:|---:|---:|
| Event (Latenz 0,2 s) | 10 | 0,06 % | 0,2 s | 0,2 s | 0 / 10 |
| Polling alle 1 s | 7200 | 0,13 % | 0,4 s | 0,9 s | 0 / 10 |
| Polling alle 10 s | 720 | 1,11 % | 4,6 s | 9,2 s | 1,5 / 10 |
| Polling alle 60 s | 120 | 5,29 % | 27,6 s | 59,2 s | 2,6 / 10 |

Polling: Anfrage + Antwort = 2 Nachrichten; gemittelt über 10 Startzeitpunkte. Ø Verzögerung nur über erkannte Zustände.

**B. Prozesswerte (Füllstand)**

| Variante | Nachrichten / h | max. Fehler | Ø Fehler |
|---|---:|---:|---:|
| Periodisch 1 s | 3601 | 0,0 cm | 0,00 cm |
| Periodisch 10 s | 361 | 8,1 cm | 2,25 cm |
| Periodisch 60 s | 61 | 46,3 cm | 14,76 cm |
| Deadband 5 cm / 1 dB / 0,5 °C, max. 60 s | 335 | 5,0 cm | 2,23 cm |

**Beobachtungen**
- Für Diagnosezustände ist Event-basiert klar besser: 10 statt 720 Nachrichten und keine verpassten Zustände.
  Polling verpasst genau die kurzen Zustände (4-s-Simulation, 1-s-Zwischenzustand M), die für Audit und Service interessant sein können.
- Für kontinuierliche Prozesswerte ist der Unterschied kleiner: Deadband begrenzt den Fehler garantiert (5 cm),
  spart hier aber nur ca. 7 % Nachrichten gegenüber 10-s-Takt, weil sich der Füllstand ständig ändert.
  Bei ruhigen Prozessen wäre die Ersparnis deutlich größer.
- `maxInterval` (hier 60 s) dient als Lebenszeichen: Der Twin erkennt so auch, wenn ein Gerät nichts mehr sendet.

**Grenzen:** Simulation mit fester Latenz, kein Paketverlust, ein Gerät, Rollen ohne echte Authentifizierung.
Die API ist nur lesend und deckt einen kleinen Teil der AAS-API ab.

## Ausführen

Python 3.11:

```bash
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q                         # 16 Tests
.venv/bin/python -m dppdemo.compare                   # Tabellen oben -> out/compare.md
.venv/bin/python -m dppdemo.run_demo                  # Szenario mit In-Memory-Bus
.venv/bin/python -m dppdemo.run_demo --mqtt --serve   # mit eingebettetem MQTT-Broker, API bleibt offen
```

`run_demo` schreibt nach `out/`: `aas_final.json`, `LevelSensor_LS80_0001.aasx` (z. B. im AASX Package Explorer öffnen)
und `dpp_public|operator|service.json`.

API (IDs base64url-kodiert, die URLs gibt `run_demo` aus):

```
GET /shells
GET /submodels/{smId}
GET /submodels/{smId}/$value
GET /submodels/{smId}/submodel-elements/History.0.Code/$value
GET /dpp/{aasId}?role=public|operator|service
```

## Struktur

```
dppdemo/model.py       AAS + 4 Submodels (Eclipse BaSyx Python SDK)
dppdemo/events.py      Ereignisse, JSON-Schema-Prüfung, NE107-Verdichtung
dppdemo/updater.py     Event-basierte Aktualisierung der AAS, StatusChanged-Nachricht
dppdemo/simulator.py   Szenario, Prozesswerte, Deadband
dppdemo/transport.py   In-Memory-Bus, MQTT (paho) + eingebetteter Broker (amqtt)
dppdemo/api.py         REST-API (Teilmenge AAS-API Part 2) + DPP-Endpunkt
dppdemo/dpp.py         Value-only-Darstellung, DPP-Sichten je Rolle
dppdemo/compare.py     Event vs. Polling, Deadband vs. periodisch
dppdemo/run_demo.py    End-to-End-Lauf, Export JSON/AASX
```

## Nächste Schritte (Ideen für die Masterarbeit)

- Submodel `DiagnosticState` mit IDTA-Templates abgleichen (z. B. Time Series Data, Asset Interfaces Description)
  und echte semantische IDs (ECLASS / IEC CDD) verwenden.
- Echte Gerätedaten statt Simulation: Diagnosen über OPC UA oder ein vorhandenes Geräteprotokoll lesen.
- AAS-Server mit Standard-Implementierung (Eclipse BaSyx Java, Docker) und AAS-Event-Format nach Spezifikation.
- Zugriffsrechte richtig umsetzen (Authentifizierung, Attribut-basierte Zugriffskontrolle).
- Versionierung und Aufbewahrung des Verlaufs: Was gehört dauerhaft in den Produktpass, was nur in den Betrieb?
