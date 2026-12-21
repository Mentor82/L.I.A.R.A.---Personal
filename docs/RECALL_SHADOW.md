# Recall-Gate im Shadow-Modus

Der Beobachter in `app/services/recall_shadow.py` bewertet, ob ein automatischer Abruf aus **derselben Unterhaltung** sinnvoll sein könnte. Er steuert weder die Antwort noch die Werkzeugauswahl. Er lädt keine zusätzlichen Daten, speichert keine Erinnerungen und ändert weder Berechtigungen noch den Prompt. Die bisherige Kontextsuche, Korrekturen und das Speichern von Chatnachrichten laufen unverändert weiter.

## Offline prüfen

Im Projektstamm in PowerShell mit der Python-Umgebung des Projekts ausführen. Die Tests schalten den Beobachter pro Fall ein und aus und nutzen synthetische Nachrichten, SQLite und simulierte Dienste.

```powershell
$env:PYTHONPATH = "app"
$env:DATABASE_URL = "sqlite:///test-local-chat.db"
python -m pytest -q app/tests/test_recall_shadow.py --log-cli-level=INFO --basetemp=".pytest_cache/recall-$([guid]::NewGuid())"
```

Der Schalter `RECALL_SHADOW_ENABLED` ist standardmäßig `false`. Für eine lokale Beobachtung mit Testdaten vor dem Start des jeweiligen Backendprozesses auf `true` setzen. Das bestehende Python-Logging muss für `services.recall_shadow` die Stufe INFO ausgeben. Zum Ausschalten auf `false` setzen und den Prozess neu starten. Normaler Chat und Streaming können in verschiedenen Prozessen laufen.

## Auswertung

Ein möglicher synthetischer Eintrag für eine alternative Textfassung lautet

```text
recall_shadow v=1 route=stream policy=deny need=bound_history_only reason=text_revision history=present memory=on concept_calls=1 decision_us=14
```

* `policy` beschreibt die hypothetische Zulässigkeit eines automatischen Abrufs. `deny` steht für einen Ausschluss durch Modus, deaktiviertes Gedächtnis oder ungültigen Sitzungskontext. `unknown` bedeutet fehlende Angaben. `allow` setzt aktiviertes Gedächtnis und bestätigte Sitzung voraus. Es erteilt keine Zugriffsrechte auf einzelne Quellen, andere Sitzungen, Projekte oder Werkzeuge.
* `need` unterscheidet `direct` (direkt beantwortbar), `bound_history_only` (gebundener Verlauf), `recall_candidate` (möglicher Erinnerungsbedarf), `ambiguous` (unklarer Bezug) und `unavailable` (keine belastbare Regel oder fehlende Eingaben). `reason` nennt die auslösende Regel. Die Regeln sind überwiegend deutschsprachig. Eine wiederholte Frage mit vorangegangener Antwort ist ein Hinweis auf Gesprächsbezug, kein Nachweis eines erledigten Auftrags.
* `history` unterscheidet `unknown`, `empty` und `present`. Im normalen Chat werden Verlauf und Einstellungen nur ausgewertet, falls der jeweilige Pfad sie ohnehin geladen hat. Der Beobachter läuft dort beim Verlassen des Handlers. Beim Streaming wird nach der Sitzungsprüfung und dem Laden der Historie unter der Generierungssperre beobachtet. Vorher abgewiesene Streams erreichen diesen Punkt nicht.
* `concept_calls` zählt im Streamingrouter die versuchten automatischen Aufrufe von `get_relevant_context` einschließlich einer möglichen zweiten Korrektursuche. Andere Abfragen, explizite Werkzeuge und Trefferzahlen sind darin nicht enthalten. Die Entscheidung verwendet weder diese Zahl noch die Treffer. Der normale Chat hat an dieser Stelle keine automatische Konzeptsuche.
* `decision_us` misst nur die lokale Entscheidung in Mikrosekunden. Eingaben, Quellen, Namen und IDs werden im Shadow-Ereignis nicht ausgegeben. Bestehende Anwendungslogs haben eigene Regeln.

Im Beispiel empfiehlt der Beobachter für die Textrevision keinen neuen Abruf, der bestehende Pfad hat bereits einmal gesucht. Das ist eine sichtbare Abweichung. Sie belegt weder eingesparte Laufzeit noch die Qualität der Antwort. Für eine Bewertung der Trefferquote sind unabhängige Referenzfälle nötig. Ein unbekannter Zustand zählt dabei getrennt von einem fehlenden Treffer.
