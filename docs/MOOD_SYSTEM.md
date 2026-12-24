# 🎭 Mood System - Dynamische Stimmungsanpassung

## Übersicht

Die Anzeige am Eingabefeld schätzt den Ton des Entwurfs. Im Kopfbereich des Chats und im Verlauf steht LIARAs gewählter Antwortstil. Die Regeln können Ironie und Mehrdeutigkeit nur teilweise erkennen. Aus einem Stimmungssignal folgt keine Erlaubnis für Aktionen.

Bei einer Eingabepause von 800 ms sendet der Chat den aktuellen Entwurf zur Analyse an den Server. Leere Eingaben und Texte über 5000 Zeichen überspringt er. Bei weiteren Eingaben oder beim Senden bricht der Client die Vorschau ab und verwirft veraltete Antworten. Der Analyzer speichert keine Entwürfe. Der frühere Endpunkt `/sentiment/history` liefert für ältere Clients eine leere Liste.

### Bezug und Gesprächskontext

„Ich bin genervt, aber nicht von dir“ benennt Ärger und schließt LIARA als Adressatin aus. Die Anzeige trennt das von direkter Kritik. Bei einem isolierten 😡 bleibt der Bezug offen. Der Textton kann negativ sein, während LIARA neutral reagiert. Das Emoji allein begründet weder Stress noch eine Freigabe.

Bei mehrdeutigen Formulierungen wie „Du spinnst 😂“ berücksichtigt der Chat die letzten beiden Beiträge des aktuellen Austauschs im selben Konto und Chat. Ein vorheriger Scherz erlaubt einen lockeren Ton. Nach einem Hinweis auf Datenverlust reagiert LIARA ruhig und sachlich. Ohne erkennbaren Bezug bleibt der Stil neutral. Bei einer alleinstehenden Neckerei prüft LIARA vor der Ausgabe, ob die Antwort zum Kontext passt. Deutet sie die Neckerei nach einem Witz als Lob oder Beleidigung, ersetzt LIARA sie durch eine kurze selbstironische Antwort. Fehlt bei geschildertem Datenverlust die konkrete Rückfrage, fragt LIARA nach fehlenden Dateien und einer intakten Sicherung. Die Vorschau im Entwurf hat keinen Zugriff auf den Chatverlauf. Die Regeln erkennen ausgewählte Formulierungen und können Ironie oder indirekte Bezüge übersehen.

## 🎨 Verfügbare Moods

### 1. Neutral 😌
**Beschreibung:** Ausgewogen und aufmerksam

**Trait-Modifiers:**
- `warm`: 0.7
- `playful`: 0.5
- `analytical`: 0.7
- `calm`: 0.7

**Verwendung:** Standard-Mood, ausgewogene Basis

---

### 2. Energetic ⚡
**Beschreibung:** Enthusiastisch und motivierend

**Trait-Modifiers:**
- `warm`: 0.8 ↑
- `playful`: 0.9 ↑↑
- `analytical`: 0.6 ↓
- `calm`: 0.5 ↓

**Verwendung:** Nach erfolgreichen Tasks, positivem Feedback

---

### 3. Calm 🌙
**Beschreibung:** Ruhig und stabilisierend

**Trait-Modifiers:**
- `warm`: 0.9 ↑
- `playful`: 0.3 ↓↓
- `analytical`: 0.6 ↓
- `calm`: 1.0 ↑↑

**Verwendung:** Bei Stress, negativem Feedback, Entspannung

---

### 4. Supportive 💜
**Beschreibung:** Emotional unterstützend

**Trait-Modifiers:**
- `warm`: 1.0 ↑↑
- `playful`: 0.4 ↓
- `analytical`: 0.5 ↓
- `calm`: 0.8 ↑

**Verwendung:** Bei Stress, Hilfesuche, emotionalen Themen

---

### 5. Focused 🎯
**Beschreibung:** Konzentriert und analytisch

**Trait-Modifiers:**
- `warm`: 0.5 ↓
- `playful`: 0.2 ↓↓
- `analytical`: 1.0 ↑↑
- `calm`: 0.6

**Verwendung:** Bei Arbeit, Projekten, technischen Themen

---

### 6. Playful 🎨
**Beschreibung:** Humorvoll und kreativ

**Trait-Modifiers:**
- `warm`: 0.7
- `playful`: 1.0 ↑↑
- `analytical`: 0.4 ↓
- `calm`: 0.5 ↓

**Verwendung:** Casual Chat, Kreativität, Entspannung

---

## 🔍 Automatische Mood-Detection

Explizite Stilwünsche haben Vorrang. Die Erkennung berücksichtigt unter anderem Verneinungen, Zitate, einzelne Emojis und den Unterschied zwischen einer Bitte um Hilfe und einem abgeschlossenen Auftrag. Ohne klares Signal wählt sie eine ausgewogene Antwort.

| Beispiel | Interaktion | Antwortstil |
| --- | --- | --- |
| Bitte sachlich bleiben 😉 | request_factual | focused |
| Keine Witze, bitte | request_calm | calm |
| Ich bin überfordert | stressed_user | supportive |
| Hilf mir beim Code | seeking_help | supportive |
| Das war nicht gut | negative_feedback | calm |
| Danke! | positive_feedback | energetic |
| Projekt abgeschlossen | task_completed | energetic |
| Prüfe den Code | work_focused | focused |
| Hallo | casual_chat | playful |
| Wie spät ist es? | neutral | neutral |

## 💻 API Endpoints

### GET /mood/status
Hole aktuellen Mood-Status

**Response:**
```json
{
    "current_mood": "supportive",
    "intensity": 0.5,
    "trait_modifiers": {
        "warm": 0.5,
        "playful": 0.2,
        "analytical": 0.25,
        "calm": 0.4
    },
    "last_interaction": "stressed_user",
    "interaction_count": 3,
    "last_update": "2025-12-03T00:30:18.656074"
}
```

---

### POST /mood/update
Manuelles Mood-Update

**Request:**
```json
{
    "interaction_type": "task_completed",
    "intensity": 0.8
}
```

**Response:**
```json
{
    "new_mood": "energetic",
    "status": { ... }
}
```

---

### POST /mood/detect
Erkenne Interaktions-Typ aus Message

**Request:**
```json
{
    "message": "Ich bin total gestresst mit meinen Aufgaben!"
}
```

**Response:**
```json
{
    "message": "Ich bin total gestresst...",
    "detected_interaction": "stressed_user",
    "recommended_mood": "supportive",
    "current_mood": "neutral"
}
```

---

### GET /mood/modifiers
Hole aktuelle Trait-Modifiers

**Response:**
```json
{
    "current_mood": "supportive",
    "trait_modifiers": {
        "warm": 1.0,
        "playful": 0.4,
        "analytical": 0.5,
        "calm": 0.8
    },
    "system_prompt_modifier": "Fokussiere dich auf emotionale Unterstützung..."
}
```

---

### POST /mood/reset
Reset Mood zu Neutral

**Response:**
```json
{
    "status": "reset",
    "mood": { ... }
}
```

---

### GET /mood/states
Liste alle verfügbaren Moods

**Response:**
```json
{
    "available_moods": ["neutral", "energetic", "calm", ...],
    "interaction_types": ["task_completed", "stressed_user", ...],
    "mood_descriptions": {
        "neutral": "Ausgewogen und aufmerksam",
        ...
    }
}
```

---

## Verlauf und Antwortstil

Der persönliche Verlauf liegt pro Benutzer in PostgreSQL. GET /mood/history liefert standardmäßig die zehn neuesten Einträge, maximal 50. Das Dashboard stellt sie chronologisch dar und aktualisiert sie gemeinsam mit dem Status alle zehn Sekunden. POST /mood/reset setzt den Zustand zurück und erhält den Verlauf.

Der Streaming-Chat plant den Antwortstil anhand der aktuellen Nachricht. Er verwendet ihn für den Prompt, die Metadaten und die gespeicherte Antwort. Nach einer regulären Antwort oder einer direkten Aktionsbestätigung wird der Zustand aktualisiert. Die Vorschau beim Tippen ändert ihn nicht.

Der angemeldete Chat erwartet eine sichtbare Abschlussantwort. Eine erfolgreiche Werkzeugausführung allein genügt dafür nicht. Bleibt die abschließende Antwort leer, fehlt die Abschlussmeldung oder meldet der Anbieter ein erreichtes Ausgabelimit, erzeugt der Stream keinen erfolgreichen Chatabschluss und keinen neuen Stimmungseintrag. Eine schon ausgeführte Aktion kann dennoch wirksam sein. Vor einer Wiederholung das Ergebnis prüfen.

Der Client erzeugt für jede neue Nachricht eine UUID als `turn_id`. Bei erneutem Versand derselben Nachricht müssen Sitzung und UUID gleich bleiben. Die automatische Token-Erneuerung verwendet denselben Request-Body. Das Backend zählt eine solche Nachricht pro Konto und Sitzung höchstens einmal im Stimmungsverlauf. Ohne UUID verwendet der Streaming-Generator die gespeicherte Nachrichten-ID, sofern vorhanden. Bei bestehender Sitzung und UUID weist der angemeldete Streaming-Endpunkt parallele Anfragen mit derselben ID und bereits im Stimmungsverlauf abgeschlossene Nachrichten vor der Aktionsausführung mit HTTP 409 ab. Die Sperre gilt bis zum Streamende, maximal eine Stunde. Ohne Abschluss bleibt eine bereits ausgeführte Aktion möglich. Texte mit einer neuen ID bleiben eigenständige Nachrichten.

Das Dashboard zeigt den letzten kontoweiten Zustand. Der Chat übernimmt ihn nur, wenn er aus derselben Sitzung stammt. Bei einem Wechsel startet der Antwortkontext neutral, auch bei der Rückkehr aus einem anderen aktiven Chat. Die Abweichung der Intensität vom Referenzwert 0,5 halbiert sich alle sechs Stunden. Nach 24 Stunden gilt der neutrale Ausgangszustand. Die Berechnung beim Lesen erzeugt keine Verlaufseinträge. Vor dem Start des geänderten Backends ist die Alembic-Migration `a12f4ed601ac` erforderlich.

Die Intensität steuert die Gewichtung der Stileigenschaften. Ein einzelnes Emoji ohne Text zählt bei einem erkannten Signal mit 0,35, ein normaler Austausch mit 0,5, bestimmte verstärkte Formulierungen mit 0,7 und ein ausdrücklicher Stilwunsch mit 0,8. Wiederholung allein erhöht die Intensität nicht. Das API-Feld confidence ist ein interner Regelwert ohne statistische Kalibrierung.

Die Zuordnungen und Prompttexte stehen in [mood_system.py](../app/liara_engine/memory/mood_system.py). Beispiele und Grenzfälle stehen in [test_mood_detection.py](../app/tests/test_mood_detection.py).
