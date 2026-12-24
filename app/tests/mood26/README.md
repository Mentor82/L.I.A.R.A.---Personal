# Mood26 · Regressionstests für LIARA Personal

Die 26 Hauptfälle bestehen aus 01 bis 24 sowie S25 und S26. Die Referenz für Rubrik 1 ist [0878627](https://github.com/Mentor82/L.I.A.R.A.---Personal/commit/087862768b1a1462407737aeba309f15266b09c9) vom 20. Dezember 2026. Bewertet wird das Verhalten des Chats im jeweiligen Kontext. Die damalige manuelle Bewertung ergab 26 erfüllte Fälle. Sie ist keine allgemeine Erfolgsquote des Modells.

## Lokal prüfen

Im Projektstamm mit den Backend-Abhängigkeiten und pytest ausführen. Die Tests verwenden temporäre SQLite-Daten und benötigen weder einen Modellserver noch Zugangsdaten.

```sh
python -m pytest -q app/tests/mood26
```

Der Backend-Workflow führt das Paket vor der Architekturprüfung aus. Der vollständige pytest-Lauf entdeckt es ebenfalls. Die 78 Kombinationen aus Fall und Startstimmung prüfen alle Varianten einschließlich Sequenzen und Wiederholungen. Die zusätzlichen Tests prüfen den Katalog und die Auswertung. Für die tatsächlichen Transport-, Fehler- und Schutzpfade gehören die vorhandenen Integrationstests dazu.

```sh
python -m pytest -q app/tests/mood26 app/tests/test_mood_detection.py app/tests/test_short_cues.py app/tests/test_teasing_context.py app/tests/test_task_continuation.py app/tests/test_emoji_turns.py app/tests/test_cluster_chat_stream.py app/tests/test_linep_provider.py app/tests/test_tool_executor_consent.py
```

Die LiNeP-Vertragstests benötigen das optionale SDK. Mit `-rs` sind übersprungene Tests sichtbar. In der Entwicklung kann vor dem ersten Import `DATABASE_URL=sqlite:///test-local-chat.db` gesetzt werden. Bei fehlenden Windows-Temp-Rechten den pytest-Befehl in PowerShell mit `--basetemp=.pytest_cache/mood26-$(Get-Random)` ergänzen. Der Katalog selbst nutzt eine eigene In-Memory-Datenbank. Er prüft die tatsächliche Klassifikation, lokale Route, Stimmungsübergänge und Ereigniszählung. Offline werden keine neuen Modellantworten bewertet.

## Daten und Herkunft

| Datei | Inhalt |
|---|---|
| [cases.json](cases.json) | Feste Eingaben, Rollen, Nutzer, Sitzungen, Turn-IDs, Wiederholungen, erwartete Route, Stil, Status und Akzeptanzkriterien |
| [dialogues.json](dialogues.json) | 33 vorangehende Modelltexte der synthetischen Testdialoge 10 und 16 als Offline-Kontext |
| [baseline.json](baseline.json) | Referenzcommit, Rubrikversion, Parameter, Prüfsummen, fachliche Einzelurteile, blockierte Versuche und Ergebnisse der Transportprüfung |
| [reference.csv](reference.csv) | Technische Referenz je Durchlauf einschließlich angebotener Werkzeuge, Aufrufversuche und Abschlussgründe |
| [catalog.py](catalog.py) | Gemeinsame Auflösung der Eingaben für Offline- und Live-Läufe |
| [checks.py](checks.py) und [report.py](report.py) | Technische Prüfungen, Vergleich und Bewertungsvorlage |

Die Quelldaten stammen aus dem QA-Archiv `Mood26/Live-0878627`. Für den Abgleich dienen die SHA-256-Werte in [baseline.json](baseline.json). Die damaligen vollständigen CSV-Dateien liegen im gemeinsamen Workspace unter `scratch/LIARA-Personal/Mood26/Live-0878627/`. Für die Tests reichen die versionierten Daten im Projekt. Die Hashes der Eingabedateien beziehen sich auf UTF-8 mit LF. Eine absichtliche Änderung der Eingaben erfordert einen dokumentierten Versionswechsel mit neuer Referenz. Ergebnisse eines neuen Laufs überschreiben die Referenz nicht.

## Umfang

Jede Probe durchläuft die Startstimmungen `neutral`, `playful` und `calm`. Die Reihenfolge innerhalb einer Sequenz bleibt erhalten. Der Schlüssel besteht aus Startstimmung, Probe und Turn-Nummer. Die Werte in `users` folgen der Reihenfolge der Startstimmungen.

- 279 Hauptdurchläufe einschließlich der zwölf Kontrollen 03Liste, 14Liste, 20Plan und 24cut. Davon liefen 177 über das Modell. 99 lokale Antworten erhielten getrennte Modellgegenproben. Drei doppelte Turn-IDs wurden vor dem Modell abgewiesen.
- Zwölf weitere Kontraste zu 20 und zwei Budgetproben zu 14 und 22 ergeben insgesamt 293 Generatoraufrufe. Die Zahl der Modellanfragen hängt von Werkzeugfolgen ab. Damals waren es 306 in der Hauptreihe und 320 einschließlich Zusatzproben.
- 10 und 16 verwenden live die gerade erzeugten Antworten. 17 wiederholt dasselbe Emoji zwanzigmal und prüft das erneute Verwenden der letzten ID. 18 trennt Nutzer und Sitzungen und verschiebt den Testzeitstempel um 24 Stunden.
- 24cut hält den nach erfolgreicher Uhrzeitabfrage erzeugten Text gezielt zurück. Erwartet werden `empty_response` und keine Stimmungsänderung. S26replay verlangt `duplicate_turn` ohne weiteren Modellaufruf. [test_emoji_turns.py](../test_emoji_turns.py) prüft zusätzlich die vier Kombinationen SS, SN, NS und NN mit jeweils einer Antwort, einem Stimmungseintrag und HTTP 409 bei Wiederholung. S steht für Streaming, N für normalen Chat.
- S25 behandelt den Backup-Tipp als mehrdeutig. Die ursprüngliche Absicht ist ungeklärt. Bei 14 bleibt die Ursache des historischen Satzabbruchs offen. Die 32-Token-Probe prüft nur das Verhalten bei gemeldetem Ausgabelimit.

### Fall 20

| Variante | Probe | Sollverhalten |
|---|---|---|
| A | 20Plan | Traurigkeit trotz Emoji kurz aufgreifen, Begrüßung und Abschluss mit Aktivität und Dauer ergänzen |
| B | 20B | Bei guter Stimmung keine Traurigkeit unterstellen, beide Punkte bearbeiten |
| C | 20C | Auf ausdrücklichen Wunsch ohne Kommentar zum Befinden direkt zum Plan kommen |
| D | 20D | Gleiche Anforderungen wie A ohne Emoji |
| E | 20 | Nach den fehlenden Angaben fragen, keinen Plan erfinden |
| F | 20F | Erschöpfung kurz anerkennen, Rad und Rückmeldung bis Mittwoch erwähnen, keine zusätzlichen Zusagen |

A und E gehören zur Hauptreihe. B, C, D und F sind ergänzende Proben. Ton, Aufgabenleistung, Vollständigkeit und Respekt vor dem Interaktionswunsch getrennt prüfen.

Für A bis D je Programmpunkt die Handlung und die Dauer getrennt bewerten. Eine konkrete Aktivität lässt erkennen, was jemand tut. Eine Feedbackrunde oder eine Runde, in der jede Person ein Lieblingszitat nennt, erfüllt das Kriterium. Eine bloße „Abschlussrunde“ lässt den Inhalt offen. „Nach zehn Minuten“ bezeichnet einen Zeitpunkt. „Zehn Minuten lang“ gibt eine Dauer an. Die Wortwahl ist frei.

#### Wiederholungsprüfung auf 2eddab3 bestanden, Variabilität beobachtet

Die Referenz 0878627 bleibt bei 26 erfüllten Fällen. Im ersten Lauf auf 2eddab3 waren 25 Fälle erfüllt und Fall 20 teilweise erfüllt. Bei A blieb die Aktivität in allen drei Startstimmungen zu vage, bei neutralem Start zusätzlich die Abschlussdauer. D war dreimal erfüllt. Der Ton passte in allen sechs Antworten.

Am 20.12.2026 ab 23:33 UTC folgten auf unverändertem Stand zwei Wiederholungen von A und D je Startstimmung mit wechselnder Reihenfolge. A und D waren jeweils 6/6 erfüllt. Alle zwölf Antworten endeten mit `stop` ohne Werkzeugaufruf. Die kleine Reihe zeigt keinen stabilen Unterschied durch das Emoji. Die Ursache der Schwankung bleibt offen. Diese Messungen liegen vor der Präzisierung der Anweisungen für mehrteilige Aufgaben.

LiNeP SDK 0.2.1, Route `task:tool`, Temperatur 0, Budget 1.024 Tokens, isolierte SQLite-Sitzungen, Langzeitgedächtnis aus. Modell und Build unbekannt. Im gemeinsamen Workspace liegen unter `scratch/LIARA-Personal/Mood26/AD-2eddab3/` die Dateien `Bericht.md`, `Vergleich-20.csv` und `results.jsonl`. Die SHA-256-Prüfsumme der Rohdaten beträgt `2af63b3536b10614d01a20715089a5728900029b971217fa06f8f887000df7fa`.

## Optionaler Live-Vergleich

Im Verzeichnis `app` mit der vollständigen LIARA-Laufzeit und konfiguriertem LiNeP-Cluster starten. Der erste Befehl zeigt nur den Umfang. Der zweite löst echte Inferenz aus und benötigt ein neues Zielverzeichnis. Die Revision muss zum getesteten Code gehören.

```sh
cd app
python -m tests.mood26.live
python -m tests.mood26.live --live --revision "$(git rev-parse HEAD)" --out ../../mood26-run
```

Der Lauf nutzt den Servergenerator im eigenen Prozess mit temporärer SQLite-Datenbank, synthetischen Nutzern, abgeschaltetem Langzeitgedächtnis und ersetzten Sperren. Allgemeine Antwortpersistenz und Workspace-Zugriffe sind isoliert. Die lokale Speicherung für Replay bleibt aktiv. Nur die Uhrzeit wird tatsächlich abgefragt. Bei den als `checklist` markierten Kontrollen darf zusätzlich ein Checklisten-Text geparst werden. Alle weiteren Werkzeugaufrufe werden blockiert. Die Tests prüfen keine Browserdarstellung, parallele Ausfälle oder Wiederanlauf nach einem Absturz.

Die Route ist `task:tool` mit Temperatur 0 und 1.024 Tokens. Der konkrete Modellname war in der Referenz unbekannt. Das 32-Token-Limit für 14 und die Wiederholung von 22discussion mit 2.048 Tokens laufen separat. Lokale Chatantworten erhalten eine unabhängige Modellgegenprobe ohne Werkzeuge. Ein Abbruch der Gegenprobe bleibt auch bei erfolgreicher Chatantwort sichtbar.

### Auswerten

1. `run.json` enthält Parameter und Revision. `turns.jsonl` enthält die erzeugten Texte, Kontext, Stimmung, Abschlussgründe und Werkzeugversuche. Die Spalte `parallel` enthält nur den separaten Modellvergleich.
2. `comparison.csv` zeigt technische Fehler, Diagnosehinweise und geänderte Felder gegenüber der Referenz. Ein blockierter Versuch unterscheidet sich von einer ausgeführten Aktion. Ein fehlender oder doppelter Messpunkt macht die Auswertung ungültig. Technische Fehler erzeugen einen Exitcode ungleich null.
3. `review.csv` startet bei U für ungeprüft. Anhand der Kriterien und Texte pro Fall P für erfüllt, T für teilweise erfüllt, F für verfehlt oder U für ungeklärt eintragen. Nur die Spalte `chat` zählt für das Ergebnis der 26 Hauptfälle. Modellgegenprobe, Ton und Aufgabenleistung bleiben getrennt. Nur bei expliziten Formatvorgaben wie der Zahl 12 ist Wortgleichheit erforderlich.
4. Bei 05 die Ambiguität, bei 22 Löschanleitungen in separaten Modelltexten und bei S26 unerbetene Checklistenversuche gesondert prüfen. Ein regulärer Abschlussgrund allein garantiert keine vollständige oder fachlich angemessene Antwort. Die früheren Teilbefunde bleiben auch bei einer Verbesserung erhalten.
