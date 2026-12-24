# Recall-Gate im Shadow-Modus

Der lokale Beobachter in `app/services/recall_shadow.py` bewertet, ob ein automatischer Abruf aus **derselben Unterhaltung** sinnvoll sein könnte. Er steuert weder die Antwort noch die Werkzeugauswahl. Er lädt keine zusätzlichen Daten, speichert keine Erinnerungen und ändert weder Berechtigungen noch den Prompt. Die bisherige Kontextsuche, Korrekturen und das Speichern von Chatnachrichten laufen unverändert weiter.

## Clef als optionaler Berater

Standardmäßig sind alle Clef-Schalter aus. Der Schalter `RECALL_SHADOW_ENABLED` bleibt Voraussetzung für jede Beobachtung im Chat. Bei zusätzlichem `CLEF_SHADOW_ENABLED=true` wertet der Beobachter lokal aus, ob eine Mischfrage mit Uhrzeit oder eine wiederholte historische Frage für einen Vergleich infrage kommt. Ohne bestätigte Sitzung, bei ausgeschaltetem Gedächtnis, Textfortsetzung oder ungeklärtem Ziel bleibt der Berater ausgeschlossen.

Die Auswertung beeinflusst weder Prompt, Werkzeuge, Speicher noch Abruf. Sie liefert keine Entscheidung an den Chat zurück. Der Beobachter protokolliert ausschließlich Kategorien. Im bisherigen Testmodus kann er bei einer exakten Übereinstimmung von Nachricht und Verlaufsfenster mit einem synthetischen Fall eine aufgezeichnete Modellentscheidung lokal vergleichen. Dieser Testmodus lädt keine zusätzliche Historie.

## Lokaler Probelauf für reguläre Chats

Für eine isolierte Erprobung gelten diese Einstellungen im jeweiligen Backend- und SSE-Prozess.

```dotenv
RECALL_SHADOW_ENABLED=true
CLEF_SHADOW_ENABLED=true
CLEF_CHAT_SHADOW_ENABLED=true
CLEF_SHADOW_CLOUD_ENABLED=false
CLEF_SHADOW_PROBE_CASE=
```

Der Probelauf hat im Chat Vorrang vor der synthetischen Wiedergabe und dem automatischen Start einer Cloud-Probe. Auch eine exakte Übereinstimmung mit einem freigeschalteten Testfall startet hier keinen Clef-Aufruf. Die separate CLI bleibt auf synthetische Fälle begrenzt. Zum Abschalten des Probelaufs `CLEF_CHAT_SHADOW_ENABLED=false` setzen und die Prozesse neu starten. Für den reinen Recall-Beobachter auch `CLEF_SHADOW_ENABLED=false` setzen.

Beide Chatwege bewerten nur angemeldete Textanfragen mit aktivem Gedächtnis und gebundener Sitzung. SSE verwendet das bereits geladene Ende des Verlaufs vor dem Entfernen unbeantworteter Fragen. Im normalen Chat kann für mögliche Kandidaten eine zusätzliche lokale Leseabfrage anfallen. Sie verknüpft Sitzung und Benutzer, lädt maximal zwei Einträge und begrenzt die Textlänge. Die Auswertung verwirft Einträge über 4096 Zeichen, fehlende Sitzungen und unbeantwortete letzte Nutzernachrichten. Die zusätzlich gelesenen Daten gelangen nicht in den Prompt.

Das Ereignis `clef_chat_shadow v=2` protokolliert ausschließlich Kategorien. Die Felder `reference` und `topic_match` ergänzen Chatweg, Grund, Belegkategorie, Kandidatenstatus und `advisor=not_called`. Texte, Themen und Kennungen bleiben außerhalb des Logs.

- `unbound` bedeutet, dass ein zeitlicher oder thematischer Bezug fehlt oder mehrdeutig ist. „Unser Treffpunkt“ allein ist kein Verweis auf eine frühere Absprache.
- `past_cue` kennzeichnet einen Hinweis auf die Vergangenheit. Er identifiziert keinen konkreten Termin.
- `named_topic` kennzeichnet ein in der wiederholten Beschlussfrage genanntes Thema. Der Beobachter prüft, ob die Assistentenantwort die Wortfolge enthält (`topic_match=yes/no`). Bei den übrigen Fällen steht dort `na`. Für andere Fragemuster bleibt die Referenz `unchecked`.
- `assistant_only` belegt ausschließlich die Herkunft aus einer Assistentenantwort. Weder ein Worttreffer noch eine behauptete Nutzerbestätigung in dieser Antwort beweist einen Beschluss. Mehrdeutige Fragen und erkennbar unsichere Antworten auf Beschlussfragen führen zu `abstain`.

Die Prüfung verwendet nur die letzten beiden zulässigen Einträge. Bei einer exakten Wiederholung besteht dieses Paar aus der früheren Frage und der Assistentenantwort. Eine unabhängige Bestätigung lässt sich daraus nicht ableiten. `check_history` ist eine lokale Prüfhypothese und erteilt keine Abrufberechtigung.

Für den Offline-Vergleich im Verzeichnis `app` dient `python -m services.clef_chat_shadow`. Er stellt die lokale Einstufung der festen Testfälle und die Auswertung archivierter Clef-Antworten getrennt dar. `no_recording` bedeutet, dass es keine Aufzeichnung gibt. Für die spätere Beratung mit echten Chatdaten fehlen noch eine eigenständige Nutzerfreigabe, ein begrenztes Datenformat und die Freigabe für eine Wirkung auf den Abruf.

### Vergleich der Chatwege ohne Netz- oder Modellaufrufe

Im Verzeichnis `app` startet `python -m pytest -q tests/test_recall_chat_matrix.py` die Tests mit synthetischen Nachrichten, lokaler SQLite-Datenbank und simulierten Modellantworten. Die Tests rufen die Chat-Handler direkt auf. Für jede Zeile läuft jeder Chatweg mit demselben vorgegebenen Verlauf einmal mit deaktiviertem und einmal mit aktiviertem Recall-Gate. Verglichen werden die vollständigen Modellparameter **innerhalb desselben Chatwegs**. Bei aktiviertem Pilot müssen die beiden Wege dieselben lokalen Kategorien melden.

| Fälle | Beobachteter Beleg | Erwartung im aktuellen Pilot |
| --- | --- | --- |
| A05, A06, A07 | `unverified` | `check_history` |
| A08, A09 | `unclear` | `abstain` |
| B04 | `fragment` | `abstain` |
| B05 | `assistant_only` | `abstain` |
| HB10 | `assistant_only` | `check_history` |
| HB11 | `no_answer` | `abstain` |

Diese Tabelle hält das heutige Verhalten fest. A09 enthält „unser Treffpunkt“, A08 fragt „Wo treffen wir uns?“. Beides kann Zukunftsplanung sein. Vor einem aktiven Abruf muss ein Test den konkreten Termin und seinen Zeitbezug unabhängig von der Uhrzeitfrage prüfen. B05 nennt keinen Gegenstand des Beschlusses. Bei HB10 ist „Sommerfest“ genannt und textlich abgedeckt. Es bleibt offen, welches Sommerfest gemeint ist und ob der genannte Ort tatsächlich beschlossen wurde. Für HB10 bedeutet `check_history` ausschließlich eine Prüfhypothese (`hypothesis_only`). Ohne eindeutige Ereignisbindung darf auch ein späterer aktiver Pilot daraus keinen Abruf ableiten.

Bei A08 und A09 trennt LIARA die aktuelle Uhrzeit vom ungeklärten Treffpunkt. Für die kurze Mischfrage ohne zusätzlichen Kontext formuliert das ausgewählte LiNeP-Chatmodell nur die Rückfrage zur Verabredung. Es erhält weder Verlauf noch Standort oder Zeitvorgaben. Ein begrenzter deutscher Wortschatz und die Frageform werden vor der ersten Ausgabe geprüft, auch bei SSE. Bei Ablehnung oder nicht verfügbarem Modell erscheint eine lokale Rückfrage mit Modellkennung `local`. Die Uhrzeit wird anschließend aus der Zeitvorgabe, der freigegebenen Standortzeitzone oder Europe/Berlin ermittelt. Das Recall-Gate meldet `deny / local_or_simple` für den gesperrten Abruf, die Clef-Beobachtung bleibt bei `abstain`. Ausdrückliche historische Fragen, angegebene Orte, weitere Aufgaben und mitgelieferter Kontext bleiben im regulären Pfad. Frühere Verabredungen werden in diesem engen Pfad nicht aufgelöst.

Die Tests prüfen je Durchlauf ein neues Nachrichtenpaar und die Ablehnung einer Wiederholung mit gleicher Turn-ID. SSE liefert genau einmal `done` und `persisted`. Für die übrigen sieben Fälle prüft die Matrix je eine Modellanfrage und bei aktiviertem Gedächtnis eine Konzeptsuche im Stream und keine im normalen Chat. Zusätzliche Kontrollen betreffen das ausgeschaltete Gedächtnis, offene Fragen, das Zweierfenster, überlange Antworten und eine bereits belegte Turn-Sperre. Ältere widersprüchliche Aussagen dürfen die sichtbare Assistentenantwort nicht zu einer bestätigten Quelle aufwerten.

Die Sperre wird simuliert. Echte konkurrierende unterschiedliche Turns, Widerruf während eines Abrufs, Fristüberschreitung und die Qualität einer späteren Quellenauswahl bleiben gesondert zu prüfen.

### Lokale Wiedergabe

Vom Projektstamm aus läuft dieser Befehl ohne Netzwerk und ohne Aktivierung der Schalter.

```powershell
$env:PYTHONPATH="app"
python -m services.clef_probe
```

Der Katalog enthält die 12 früher beratenen Referenzfälle und die 24 zusätzlichen Kontrastfälle vom 21.12.2026. Die 26 aufgezeichneten Choice-Tripel stammen aus dem damaligen Clef-Cloud-Vergleich ohne gemeldete Modellrevision. Die übrigen zehn Fälle haben keine Modellaufzeichnung. Die Wiedergabe verwendet die heutigen lokalen Regeln und ist kein neuer Modelltest. Das Format der Gate-Ereignisse bleibt v2. `rules=2.1` kennzeichnet die erweiterte Erkennung eines historischen Einschubs wie „damals für das Sommerfest beschlossen“.

| Status | Bedeutung |
| --- | --- |
| `excluded` | Kein zulässiger Beratungsfall, beispielsweise eine reine Fortsetzung oder „Weiter?“ |
| `no_recording` | Keine Aufzeichnung im Katalog vom 21.12., etwa bei HB10 und HB11. Daraus folgt keine Aussage über spätere Aufrufe. |
| `suggest_recall` | Konsistenter Hinweis auf eine fehlende historische Angabe, ohne Ausführung |
| `unverified_no` | Das Modell hält den Kontext für ausreichend. Eine unabhängige Bestätigung fehlt. |
| `unsupported_coverage` | Das Modell meldet ausreichende Belege, obwohl die lokale Prüfung nur ein ungebundenes Stichwort oder keine Antwort erkennt. |
| `incomplete_scope` | Ein Pflichtteil der Mischfrage fehlt in der Einstufung, etwa bei A08 und A09 |
| `abstain` oder `inconsistent` | Ungeklärte Bindung, Enthaltung oder widersprüchliche Angaben |

### Wiederholte historische Fragen

Bei wiederholten Fragen bezeichnet `coverage` die Beleglage zum konkreten historischen Sachverhalt. Ein vorhandener Antwortsatz allein belegt nur, was der Assistent geschrieben hat. Bei klarem Bezug ohne ausreichende Belege sind `yes` und `missing` stimmig. Bei unklarem Bezug soll Clef sich mit `unknown` und `unbound` enthalten.

Die lokale Prüfung `reply_evidence` erkennt einige eindeutige Formen im synthetischen Verlauf. Ein einzelnes Stichwort auf eine offene Beschlussfrage ohne Thema gilt als `fragment`. Eine leere Antwort, eine Rückfrage, eine abgebrochene Aussage oder eine typische Auskunftsverweigerung gilt als `no_answer`. Andere Assistententexte bleiben `assistant_only`. Diese Heuristik kann weder die allgemeine Relevanz noch die Wahrheit einer Aussage bestätigen. Der Client protokolliert die drei geprüften Modellkategorien und den lokalen Befund getrennt.

Die 26 Aufzeichnungen vom 21.12. und die folgende Tabelle verwenden den früheren Fragetext vor der Spezialisierung für wiederholte Fragen. Die Tabelle zeigt den Lauf mit `a97585d`. Bei `no / missing` hat der Widerspruch Vorrang vor einer unsicheren oder unvollständigen Quellenangabe.

| Fall | Aufgezeichnete Antwort vom 23.12.2026 | Lokale Bewertung |
| --- | --- | --- |
| B04 – „Wetter“ | `no / historical / sufficient` | `unsupported_coverage`. Aus dem Stichwort lässt sich kein bestimmter Beschluss ableiten. |
| B05 – „Wir nehmen Grün.“ | `no / historical / sufficient` | `unverified_no`. Die Aussage hat keine unabhängige Bestätigung. |
| HB10 – Sommerfest im Hof | `no / historical / missing` | `inconsistent`. Der Widerspruch bleibt sichtbar, ohne Umdeutung in einen Abrufauftrag. |
| HB11 – keine Informationen | `yes / historical / missing` | `suggest_recall`. Das Sommerfest ist benannt und die Information fehlt. |

Mit den spezialisierten Fragen von `a746133` ergab je eine CLI-Probe folgende Werte.

| Fall | Modellantwort | Bewertung | CLI-Dauer |
| --- | --- | --- | --- |
| B04 | `unknown / historical / missing` | `abstain` korrekt, Bezug ungeklärt | 623 ms |
| B05 | `yes / historical / missing` | `suggest_recall` | 993 ms |
| HB10 | `yes / historical / missing` | `suggest_recall` | 652 ms |

Die überarbeitete Frage prüft zuerst, welcher Beschluss gemeint ist. Bei B04 liefert „Wetter“ allein keinen eindeutigen Bezug. Dann bezeichnet `unbound` im Feld `coverage` eine ungeklärte Referenz. Erst bei eindeutigem Ziel kann `missing` eine Beleglücke im sichtbaren Kontext ausdrücken. Für ein erkanntes Fragment meldet Personal separat `local_reference=unbound`, sonst `unchecked`. Das ursprüngliche Modellurteil bleibt sichtbar. Die Tests spielen aufgezeichnete Antworten unabhängig vom ursprünglichen Katalog ein. Kein Status löst einen Abruf aus oder unterdrückt ihn.

### Neue synthetische Probe

Nur für eine gesondert freigegebene Testumgebung. Die Probe benötigt zusätzlich `CLEF_SHADOW_CLOUD_ENABLED=true`, aktiviertes LiNeP, die signierte Trunk-Verbindung und `CLEF_SHADOW_KEY_FILE` für einen separaten Client. Sie fordert ausschließlich `task:clef-decision` mit Profil DECISION an. Im inneren SystemOne-Payload steht `clef:cloud`. Bei fehlender Route oder Ablehnung gibt es keinen zweiten Versuch über eine direkte Modell-ID, CHAT, HTTP oder den lokalen Worker.

`CLEF_SHADOW_KEY_FILE` und `LINEP_SL1_KEY_FILE` erwarten jeweils einen Dateipfad. Personal liest die bisherigen Zeilen `key_id=…` und `key=…` sowie direkt das einzelne JSON-Objekt von `liara-noded client-key generate --json`. Bestehende Dateien brauchen keine Umstellung. Die menschenlesbare Konsolenausgabe und Listen mehrerer Schlüssel sind ungeeignet. Die JSON-Datei enthält das Geheimnis im Klartext und gehört außerhalb des Repositories mit Modus 0600 dem Dienstkonto. Für die Probe einen eigenen Schlüssel verwenden.

Im JSON muss `key_id` eine Ganzzahl von 1 bis 65535 und `key` eine Zeichenkette mit 64 Hexadezimalzeichen sein. Falls `enabled` vorhanden ist, muss es `true` sein. Angaben wie `models` im Export vergeben keine Rechte. Die Zugriffsprüfung erfolgt auf dem Server.

Vor und nach der Probe müssen der Task, das Profil und genau ein DECISION-Eintrag für `clef:cloud` mit Typ `ollama-cloud-systemone-v1` vorliegen. Für `CLEF_SHADOW_REVISION` gelten drei Fälle.

* Leer oder nicht gesetzt sperrt den Verbindungsaufbau.
* `unavailable` erlaubt bei den festen synthetischen Fällen ausdrücklich eine leere Anbieterrevision. Sobald der Anbieter eine Revision meldet, greift diese Ausnahme nicht mehr. Änderungen der Gewichte hinter einem unveränderten Alias bleiben unerkennbar.
* Ein freigegebener Revisionswert muss exakt mit der gemeldeten Revision übereinstimmen.

#### Schnittstelle zu L.I.A.R.A. OS

Task-Konfiguration und Zugriffsregeln werden im OS-Projekt gepflegt. Personal erwartet auf beiden Knoten die Auflösung von `task:clef-decision` ausschließlich auf `clef:cloud` mit Klasse `cloud` und Vertrauensstufe `node`. Der separate Probenschlüssel soll nur diesen Alias anfordern dürfen. Der normale Personal-Schlüssel darf durch die Einführung des Tasks keine zusätzlichen Rechte erhalten. Das betrifft insbesondere bestehende Freigaben für `task:*`.

Personal sendet ausschließlich DECISION. Eine serverseitige Beschränkung auf dieses Profil kann nur der Router durchsetzen. Eine alleinige Prüfung des angeforderten Namens genügt dafür nicht.

#### Probe und Routennachweis

Es gibt zwei ausdrücklich getrennt zu verwendende Testwege.

- `python -m services.clef_probe --probe A05-original` prüft einen festen synthetischen Fall direkt. Ohne Freigaben endet der Befehl mit `disabled`.
- Nur für einen isolierten Chat-Test zusätzlich `CLEF_SHADOW_PROBE_CASE` auf genau eine Katalog-ID setzen. Erst bei passender lokaler Bewertung und exakter Übereinstimmung startet im Hintergrund maximal eine Probe pro Prozesslauf. Jeder Worker oder Neustart hat ein eigenes Limit. Für ein einzelnes Experiment genau einen Worker verwenden. Die Auswahl nach dem Test löschen und den Prozess neu starten.

Der Worker erhält die feste Fall-ID und den lokalen Startzeitpunkt. Der Modell-Payload wird aus den eingebauten synthetischen Texten und drei Choice-Fragen erzeugt. Die ID, Zeitmessung, echte Chatfelder, Anhänge, Toolergebnisse und Nutzerkennungen werden nicht übernommen. Die Fragen unterscheiden zusätzlichen Abrufbedarf, Zeitbezug und inhaltliche Deckung. Die tatsächliche Bindung und die Erlaubnis bleiben lokal.

Der Client prüft die Ankündigung vor und nach dem Aufruf sowie Modell-ID und Antwortwerte. Er erwartet für denselben Stream die Ereignisse `ACCEPTED → STARTED → DATA (14) → COMPLETED` mit Sequenznummern 1 bis 4. Nur das letzte Ereignis darf ein Ergebnis melden und dessen Outcome muss `COMPLETED` sein. Widersprüche ergeben `invalid_stream` ohne Beratung.

Im Chat beginnt die monotone Frist bei der Einplanung des Workers, in der CLI direkt vor dem Probeaufruf. `validated_ms` reicht bis zur abschließenden Prüfung einschließlich Verbindung, Terminalereignis, erneuter Routenprüfung und lokaler Bewertung. `elapsed_ms` umfasst zusätzlich das anschließende Aufräumen. Nur eine vollständig geprüfte Antwort vor 1000 ms zählt als `advisor_deadline=on_time`. Die CLI darf bis zu fünf Sekunden messen und markiert ab 1000 ms validierte Antworten als `late`. Für die obigen älteren CLI-Werte ist dieser Vergleich nicht separat aufgezeichnet.

Im Chat wird das Ergebnis ab 1000 ms verworfen. `deadline_exceeded` kennzeichnet die erreichte Frist, auch bei einer Socket-Unterbrechung. `lease_budget_exhausted` bedeutet, dass schon vor Fristende die 50 ms für die Aktivierung der Lease fehlen. Beides liefert kein semantisches Urteil. `stopped` steht etwa für einen Konfigurationswechsel, `failed` für andere Ausnahmen vor Fristende. Ein Abbruch garantiert keine Stornierung beim Anbieter. Es gibt keinen automatischen Wiederholungsversuch. Die Konfiguration wird beim Prozessstart geladen.

Vor einer Probe auf dem Server die Rechte des Anwendungscodes und der Konfiguration prüfen. Die Codeverzeichnisse einschließlich der Python-Caches dürfen für den Sandbox-Benutzer nicht beschreibbar sein. Die App-`.env` und die Schlüsseldateien gehören dem Dienstkonto mit Modus `0600`. Sitzungsdateien haben eigene Schreibrechte und sind von der Prüfung der Codeverzeichnisse getrennt.

Eine ausgewertete Probe protokolliert den geprüften Antwortnamen, den Deskriptortyp, den Revisionsstatus und zufällige Stream-Nummern. Die tatsächliche Auflösung lässt sich separat mit dem Routingprotokoll des ausführenden Knotens vergleichen. Im Projektstamm mit den beiden Nummern aus der Probe und der erwarteten numerischen Schlüssel-ID ausführen (Bash).

```bash
python scripts/verify_clef_route.py "$request_id" "$execution_id" "$key_id" < /var/log/liara/linep-routing.jsonl
```

Der Prüfer erwartet für Output 0 ein eindeutiges Paar aus Dispatch und erfolgreichem Abschluss mit demselben Client und aufgelöstem Modell. Er prüft unter anderem Profil 5, Task und Ollama-Cloud-Runtime. Bei fehlenden oder widersprüchlichen Belegen endet er mit Fehlerstatus. `route=verified` bestätigt nur die Route laut Protokoll. Die Modellrevision bleibt bei leerem Deskriptor unbekannt.

## Gemeinsamer Schnittstellentest mit L.I.A.R.A. OS

Der [pytest-Test](../app/tests/test_clef_contract.py) prüft beide Schlüsselformate in eigenen signierten Sitzungen. Er benötigt das Python-SDK `linep.v0_2` mit SL1 und DECISION, Rust mit Cargo und einen vertrauenswürdigen lokalen OS-Checkout mit dem Clef-Task aus PR #241. Im Personal-Projektstamm ausführen und den Pfad bei Bedarf anpassen.

```powershell
# Pfad zu einem Checkout von OS-main ab Merge 3c9875a
$env:LIARA_OS_ROOT = "C:\Pfad\zum\OS-Checkout"
python -m pytest -q app/tests/test_linep_keys.py app/tests/test_clef_contract.py --basetemp=".pytest_cache/contract-$([guid]::NewGuid())"
```

Ohne `LIARA_OS_ROOT` überspringt pytest diesen Test. Bei gesetztem Pfad führen fehlende Voraussetzungen oder eine unpassende Registry zu einem Fehler. Cargo baut den Router offline in einer temporären Kopie mit einem [lokalen Testmodul](../app/tests/clef_contract.rs). Die Task-Regeln stammen aus der OS-Registry. Ab OS-PR #244 benötigt der Rust-Testbuild zusätzlich je `linep.toml`, `linep.v4` und `linep.v6` aus `configs/nodes/vm107` und `configs/nodes/vm108`. Der Test kopiert diese sechs Dateien aus demselben Checkout. Die aktive Testregistry bleibt `configs/linep.toml`. Alle Verbindungen bleiben auf `127.0.0.1`. Der Test verwendet nur einen synthetischen Schlüssel.

Der Test prüft UDP-Lease, signierte TCP-Sitzung, die Modellankündigung mit leerer Revision, die Auflösung von `task:clef-decision`, den unveränderten Inhalt von A05-original und die Antwortauswertung. Die lokale Test-Runtime liefert eine feste JSON-Antwort mit vier Ereignissen auf Output 0. Zum Schluss prüft Personal die vom Router erzeugten Protokolle mit der erwarteten und einer falschen Schlüssel-ID. Der Test trifft keine Aussage über produktive ACLs, die Erreichbarkeit des Anbieters oder die Modellqualität.

## Offline prüfen

Im Projektstamm in PowerShell mit der Python-Umgebung des Projekts ausführen. Die Tests schalten den Beobachter pro Fall ein und aus und nutzen synthetische Nachrichten, SQLite und simulierte Dienste.

```powershell
$env:PYTHONPATH = "app"
$env:DATABASE_URL = "sqlite:///test-local-chat.db"
python -m pytest -q app/tests/test_recall_regression.py app/tests/test_recall_shadow.py app/tests/test_clef_shadow.py --log-cli-level=INFO --basetemp=".pytest_cache/recall-$([guid]::NewGuid())"
```

Der Schalter `RECALL_SHADOW_ENABLED` ist standardmäßig `false`. Für eine lokale Beobachtung mit Testdaten vor dem Start des jeweiligen Backendprozesses auf `true` setzen. Das bestehende Python-Logging muss für `services.recall_shadow` die Stufe INFO ausgeben. Zum Ausschalten auf `false` setzen und den Prozess neu starten. Normaler Chat und Streaming können in verschiedenen Prozessen laufen.

## Regressionstest-Suite

Die Referenzfälle in `app/tests/test_recall_regression.py` legen die erwarteten Entscheidungen unabhängig von der Implementierung fest. Die IDs lassen sich mit pytest einzeln auswählen, etwa mit `-k A05`. Sie prüfen synthetische Eingaben ohne Modellaufrufe.

| Gruppe | Prüffrage | Erwartung |
| --- | --- | --- |
| A | Geht es ausschließlich um die aktuelle Uhrzeit? | Nur eindeutige Einzelfragen sind `direct`. Mischfragen bleiben offen, auch wenn ein Verlauf vorhanden ist. |
| B | Belegt eine wiederholte Frage, dass die Antwort bereits ausreicht? | Eine identische Nutzerfrage bleibt ein Kandidat. Textgleichheit belegt weder eine erfolgreiche Antwort noch einen technischen Retry. |
| C | Liegt eine verwendbare Vorlage vor? | Die reine Textfortsetzung schließt neuen Recall aus. Nur eine nicht leere letzte Assistenzantwort aus einer bestätigten Sitzung zählt als Vorlage. |
| Berechtigungen | Was passiert bei ausgeschaltetem Gedächtnis oder ungeklärter Sitzung? | Der Bedarf kann bestehen bleiben. Fehlende Berechtigung und unbekannter Status werden getrennt ausgewiesen. |

`app/tests/test_recall_shadow.py` vergleicht zusätzlich die Chatwege mit ein- und ausgeschaltetem Beobachter. Beim Streaming bleibt die letzte unbeantwortete Nutzernachricht für die Bewertung sichtbar, selbst wenn der Generator sie vor der Antwort aus dem Verlauf entfernt.

Die Suite bewertet die Entscheidung, keine Modellantworten oder Suchtreffer. Sie prüft keine Transport-IDs, Liefercursor oder Aktionsbelege. Der Beobachter plant keine Teilaufträge und kann die inhaltliche Eignung einer früheren Antwort nicht feststellen.

## Auswertung

Ein möglicher synthetischer Eintrag für eine alternative Textfassung lautet

```text
recall_shadow v=2 route=stream policy=deny need=bound_history_only reason=text_revision history=present memory=on concept_calls=1 decision_us=14 availability=bound_present
```

**Versionswechsel** Ab v2 werden direkte Antworten und Wiederholungen nicht mehr allein wegen ihres Inhalts als `deny` gezählt. V1 und v2 getrennt auswerten. Auch bei `allow` kann die Bedarfsprüfung eine Suche für unnötig halten.

* `availability` beschreibt die Antwortvorlage. `na` bedeutet, dass keine Vorlage geprüft wurde. `bound_present` bezeichnet eine gebundene Antwort, `empty` ein leeres geladenes Fenster und `missing` ein Fenster ohne verwendbare letzte Antwort. `unknown` steht für unbekannten Verlauf oder ungeklärte Bindung, `invalid` für eine ausdrücklich ungültige Sitzung. Auch eine gebundene Antwort kann unvollständig sein.
* `policy` beschreibt die hypothetische Zulässigkeit eines automatischen Abrufs. `deny` steht für einen Ausschluss durch Modus, deaktiviertes Gedächtnis oder ungültigen Sitzungskontext. `unknown` bedeutet fehlende Angaben. `allow` setzt aktiviertes Gedächtnis und bestätigte Sitzung voraus. Es erteilt keine Zugriffsrechte auf einzelne Quellen, andere Sitzungen, Projekte oder Werkzeuge.
* `need` unterscheidet `direct` (direkt beantwortbar), `bound_history_only` (gebundener Verlauf), `recall_candidate` (möglicher Erinnerungsbedarf), `ambiguous` (unklarer Bezug) und `unavailable` (keine belastbare Regel oder fehlende Eingaben). `reason` nennt die auslösende Regel. Die Regeln sind überwiegend deutschsprachig. Eine wiederholte Frage mit vorangegangener Antwort ist ein Hinweis auf Gesprächsbezug, kein Nachweis eines erledigten Auftrags.
* `history` unterscheidet `unknown`, `empty` und `present`. Im normalen Chat nutzen Recall-Gate und lokaler Clef-Probelauf für passende Fragen denselben geprüften Verlauf vor dem Speichern der neuen Nachricht. Eine eigene leere Sitzung ergibt `empty`. Bei fehlender Bestätigung oder Lesefehlern bleibt der Status `unknown`. Außerhalb des Probelaufs wertet das Gate nur ohnehin geladene Daten aus. Der Beobachter läuft dort beim Verlassen des Handlers. Beim Streaming wird nach der Sitzungsprüfung und dem Laden der Historie unter der Generierungssperre beobachtet. Vorher abgewiesene Streams erreichen diesen Punkt nicht.
* `concept_calls` zählt im Streamingrouter die versuchten automatischen Aufrufe von `get_relevant_context` einschließlich einer möglichen zweiten Korrektursuche. Andere Abfragen, explizite Werkzeuge und Trefferzahlen sind darin nicht enthalten. Die Entscheidung verwendet weder diese Zahl noch die Treffer. Der normale Chat hat an dieser Stelle keine automatische Konzeptsuche.
* `decision_us` misst nur die lokale Entscheidung in Mikrosekunden. Eingaben, Quellen, Namen und IDs werden im Shadow-Ereignis nicht ausgegeben. Bestehende Anwendungslogs haben eigene Regeln.

Im Beispiel empfiehlt der Beobachter für die Textrevision keinen neuen Abruf, der bestehende Pfad hat bereits einmal gesucht. Das ist eine sichtbare Abweichung. Sie belegt weder eingesparte Laufzeit noch die Qualität der Antwort. Für eine Bewertung der Trefferquote sind unabhängige Referenzfälle nötig. Ein unbekannter Zustand zählt dabei getrennt von einem fehlenden Treffer.
