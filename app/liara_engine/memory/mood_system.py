"""
Liara Mood System - Dynamische Stimmungsanpassung basierend auf Interaktionen.

Version: 2.0 (Per-user, DB-backed)

v1.x hielt den Mood-State in einem einzigen prozessweiten Python-Singleton.
Das bedeutete: eine Mood für ALLE User gleichzeitig, unterschiedliche States
je nachdem welcher der 6 Gunicorn- bzw. 3 liara-sse-Worker-Prozesse die
Anfrage bediente, und ein Reset auf neutral bei jedem Backend-Reload. Diese
Version speichert den State pro User in Postgres, wodurch alle Prozesse
denselben State sehen und er Restarts übersteht.
"""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Dict, List

from sqlalchemy import text

from core.database import SessionLocal
from liara_engine.actions.local_reply import local_reply
from liara_engine.nlp.short_cues import CUE_HINTS, needs_cue_context, short_cue
from liara_engine.nlp.teasing import TEASING, bare_reaction, loss_report, reaction
from api.models.mood_state import UserMoodState, MoodHistoryEntry
from liara_engine.nlp.sentiment_analyzer import (
    get_sentiment_analyzer, SentimentCategory, speaker_text, tone_signal,
    NOT_ADDRESSED_PROMPT, UNCLEAR_EMOJI_PROMPT,
)


class MoodState(str, Enum):
    """Verfügbare Stimmungszustände."""
    NEUTRAL = "neutral"
    ENERGETIC = "energetic"
    CALM = "calm"
    SUPPORTIVE = "supportive"
    FOCUSED = "focused"
    PLAYFUL = "playful"


class InteractionType(str, Enum):
    """Typen von User-Interaktionen."""
    REQUEST_CALM = "request_calm"
    REQUEST_PAUSE = "request_pause"
    BUILD_FEEDBACK = "build_feedback"
    REPORTED_EMOTION = "reported_emotion"
    ASSISTANT_FEELINGS = "assistant_feelings"
    QUALIFIED_FEEDBACK = "qualified_feedback"
    REQUEST_FACTUAL = "request_factual"
    NEUTRAL = "neutral"
    TASK_COMPLETED = "task_completed"
    STRESSED_USER = "stressed_user"
    CASUAL_CHAT = "casual_chat"
    WORK_FOCUSED = "work_focused"
    SEEKING_HELP = "seeking_help"
    POSITIVE_FEEDBACK = "positive_feedback"
    NEGATIVE_FEEDBACK = "negative_feedback"
    NOT_ADDRESSED = "not_addressed"
    UNCLEAR_EMOJI = "unclear_emoji"
    MAIL_HINT = "mail_hint"
    AMBIGUOUS_FEEDBACK = "ambiguous_feedback"
    BACKUP_FEEDBACK = "backup_feedback"
    INCIDENT_CONTEXT = "incident_context"
    PLAYFUL_REPLY = "playful_reply"


# Mood → Trait Intensity Mapping
MOOD_TRAIT_MODIFIERS = {
    MoodState.NEUTRAL: {"warm": 0.7, "playful": 0.5, "analytical": 0.7, "calm": 0.7},
    MoodState.ENERGETIC: {"warm": 0.8, "playful": 0.9, "analytical": 0.6, "calm": 0.5},
    MoodState.CALM: {"warm": 0.9, "playful": 0.3, "analytical": 0.6, "calm": 1.0},
    MoodState.SUPPORTIVE: {"warm": 1.0, "playful": 0.4, "analytical": 0.5, "calm": 0.8},
    MoodState.FOCUSED: {"warm": 0.5, "playful": 0.2, "analytical": 1.0, "calm": 0.6},
    MoodState.PLAYFUL: {"warm": 0.7, "playful": 1.0, "analytical": 0.4, "calm": 0.5},
}

# Interaktions-Typ → Mood Transition
INTERACTION_MOOD_MAP = {
    InteractionType.NEUTRAL: MoodState.NEUTRAL,
    InteractionType.REQUEST_CALM: MoodState.CALM,
    InteractionType.REQUEST_PAUSE: MoodState.CALM,
    InteractionType.BUILD_FEEDBACK: MoodState.FOCUSED,
    InteractionType.REPORTED_EMOTION: MoodState.NEUTRAL,
    InteractionType.ASSISTANT_FEELINGS: MoodState.NEUTRAL,
    InteractionType.QUALIFIED_FEEDBACK: MoodState.NEUTRAL,
    InteractionType.REQUEST_FACTUAL: MoodState.FOCUSED,
    InteractionType.TASK_COMPLETED: MoodState.ENERGETIC,
    InteractionType.STRESSED_USER: MoodState.SUPPORTIVE,
    InteractionType.CASUAL_CHAT: MoodState.PLAYFUL,
    InteractionType.WORK_FOCUSED: MoodState.FOCUSED,
    InteractionType.SEEKING_HELP: MoodState.SUPPORTIVE,
    InteractionType.POSITIVE_FEEDBACK: MoodState.ENERGETIC,
    InteractionType.NEGATIVE_FEEDBACK: MoodState.CALM,
    InteractionType.NOT_ADDRESSED: MoodState.CALM,
    InteractionType.UNCLEAR_EMOJI: MoodState.NEUTRAL,
    InteractionType.MAIL_HINT: MoodState.NEUTRAL,
    InteractionType.AMBIGUOUS_FEEDBACK: MoodState.NEUTRAL,
    InteractionType.INCIDENT_CONTEXT: MoodState.CALM,
    InteractionType.BACKUP_FEEDBACK: MoodState.CALM,
    InteractionType.PLAYFUL_REPLY: MoodState.PLAYFUL,
}

MOOD_PROMPTS = {
    MoodState.NEUTRAL: "Verhalte dich ausgewogen und aufmerksam.",
    MoodState.ENERGETIC: "Sei enthusiastisch und motivierend! Zeige Energie und Optimismus.",
    MoodState.CALM: "Antworte ruhig, respektvoll und ohne Witze. Gehe auf das konkrete Anliegen ein.",
    MoodState.SUPPORTIVE: "Antworte einfühlsam und konkret. Bearbeite die Aufgabe und vermeide Annahmen über Gefühle.",
    MoodState.FOCUSED: "Antworte sachlich, konzentriert und ohne Abschweifungen.",
    MoodState.PLAYFUL: "Sei humorvoll und kreativ. Greife einen Scherz locker auf.",
}

_RESPONSE_HINTS = {
    InteractionType.NOT_ADDRESSED: NOT_ADDRESSED_PROMPT,
    InteractionType.PLAYFUL_REPLY: (
        "Antworte auf die Neckerei ausschließlich mit einer kurzen selbstironischen "
        "Pointe zum vorherigen Witz. Genau ein Satz, etwa „Mein Humor läuft noch in "
        "der Betaversion. 😄“ Kein Dank, keine Wertung als Lob oder Beleidigung, keine Rückfrage."
    ),
    InteractionType.UNCLEAR_EMOJI: UNCLEAR_EMOJI_PROMPT,
    InteractionType.BACKUP_FEEDBACK: (
        "Die Reaktion kann deinem letzten Vorschlag oder der Situation mit den "
        "fehlenden Daten gelten. Frage in genau einem kurzen Satz nach, welcher "
        "dieser beiden Bezüge gemeint ist. Benenne beide Möglichkeiten. "
        "Lass die Gefühle offen und warte mit der Fehlersuche auf die Antwort."
    ),
    **{InteractionType(key): hint for key, hint in CUE_HINTS.items()},
    InteractionType.INCIDENT_CONTEXT: (
        "Greife den geschilderten Datenverlust ausdrücklich auf. Frage konkret nach den "
        "fehlenden Dateien oder der letzten intakten Sicherung. Beispiel: „Welche Dateien "
        "fehlen dir seit dem Datenverlust?“ Ein bis zwei kurze Sätze "
        "in der Du-Form. Keine Annahmen über Gefühle, keine Witze oder Rechtfertigungen. "
        "Keine Änderungen ausführen oder eine erfolgreiche Wiederherstellung behaupten."
    ),
}


def needs_reply_check(message, interaction):
    """Only a standalone reaction, never a follow-up request or quoted example."""
    return interaction in (InteractionType.PLAYFUL_REPLY, InteractionType.INCIDENT_CONTEXT) and bare_reaction(message)


def checked_reply(interaction, answer):
    """Keep the original reply unless it misses the narrow response contract."""
    if not answer or not answer.strip():
        return answer
    text = answer.casefold()
    if interaction == InteractionType.INCIDENT_CONTEXT:
        concrete = re.search(r"\b(?:datei\w*|daten\w*|backup\w*|sicherung\w*|wiederherstell\w*)\b", text)
        if not concrete or "?" not in text or re.search(r"[😂🤣😉😊😄]|du spinnst|scherz", text):
            return "Welche Dateien fehlen dir nach dem Datenverlust, und gibt es noch eine intakte Sicherung?"
    if interaction == InteractionType.PLAYFUL_REPLY and re.search(
        r"\b(?:dank\w*|lob|kompliment\w*|beleidig\w*|unhöflich|respektlos)\b", text
    ):
        return "Mein Humor läuft wohl noch in der Betaversion. 😄"
    return answer


DEFAULT_MOOD = MoodState.NEUTRAL
DEFAULT_INTENSITY = 0.5
DEFAULT_CONFIDENCE = 0.8


class MoodSystem:
    """
    Dynamisches, per-User Stimmungssystem für Liara.

    Jede Methode öffnet ihre eigene kurzlebige DB-Session (statt eine von
    außen übergebene zu teilen) - das hält es sicher innerhalb von async
    Generators/Threads, ohne sich um Session-Lifecycle-Fragen kümmern zu
    müssen (gleiches Muster wie store_memory_async in chat_streaming.py).
    """

    def __init__(self, user_id: int, session_id: int | None = None):
        self.user_id = user_id
        self.session_id = session_id
        self.last_update_applied = False

    def _effective(self, state):
        """Project the last account state without writing on reads.

        A different chat starts neutral. Six-hour half-life, hard expiry
        after one day. Database timestamps are naive UTC.
        """
        neutral = (DEFAULT_MOOD, DEFAULT_INTENSITY, DEFAULT_CONFIDENCE, None)
        if self.session_id is not None and state.last_session_id != self.session_id:
            return neutral
        if not state.updated_at:
            return neutral
        elapsed = max(0, (datetime.now(timezone.utc) - state.updated_at.replace(tzinfo=timezone.utc)).total_seconds())
        if elapsed >= 86400:
            return neutral
        weight = 0.5 ** (elapsed / 21600)
        return (
            MoodState(state.current_mood),
            DEFAULT_INTENSITY + (state.mood_intensity - DEFAULT_INTENSITY) * weight,
            state.confidence,
            state.last_interaction_type,
        )

    def _get_or_create_state(self, db, for_update: bool = False) -> UserMoodState:
        """
        Race-safe get-or-create (issue #7 item 1). The old read-then-insert
        (SELECT, then INSERT if None) let two concurrent first-requests for
        the same user both see no row and both INSERT, one of them hitting
        UserMoodState.user_id's UNIQUE constraint. INSERT ... ON CONFLICT DO
        NOTHING is one atomic statement instead - whichever request's
        INSERT actually lands becomes the row, the other's is a no-op and
        it just reads what the winner created via the SELECT below.

        for_update=True adds SELECT ... FOR UPDATE (issue #7 item 8) so the
        caller can hold a row lock across a read-modify-write - see
        update_mood().
        """
        db.execute(
            text("""
                INSERT INTO user_mood_state (user_id, current_mood, mood_intensity, confidence)
                VALUES (:user_id, :mood, :intensity, :confidence)
                ON CONFLICT (user_id) DO NOTHING
            """),
            {
                'user_id': self.user_id,
                'mood': DEFAULT_MOOD.value,
                'intensity': DEFAULT_INTENSITY,
                'confidence': DEFAULT_CONFIDENCE,
            }
        )
        if not for_update:
            db.commit()

        query = db.query(UserMoodState).filter(UserMoodState.user_id == self.user_id)
        if for_update:
            query = query.with_for_update()
        return query.first()

    @staticmethod
    def _transition(current_mood: MoodState, interaction_type: InteractionType, intensity: float):
        """One signal per turn. Repetition alone is not stronger evidence."""
        target = INTERACTION_MOOD_MAP[interaction_type]
        if interaction_type == InteractionType.NEUTRAL:
            return target, DEFAULT_INTENSITY, DEFAULT_CONFIDENCE
        confidence = 0.8 if target == current_mood else 0.7
        return target, intensity, confidence

    @staticmethod
    def chat_intensity(message: str, interaction_type: InteractionType) -> float:
        """Style strength, not a probability. Repeated emojis count as a single cue."""
        text = speaker_text(message)
        if interaction_type in (InteractionType.REQUEST_CALM, InteractionType.REQUEST_PAUSE,
                                InteractionType.REQUEST_FACTUAL):
            return 0.8
        # Negation filtering can leave only punctuation in a full spoken assessment.
        if interaction_type == InteractionType.QUALIFIED_FEEDBACK:
            return DEFAULT_INTENSITY
        if not re.search(r"\w", text) and interaction_type != InteractionType.NEUTRAL:
            return 0.35
        if interaction_type in (InteractionType.POSITIVE_FEEDBACK, InteractionType.NEGATIVE_FEEDBACK,
                                InteractionType.STRESSED_USER) and re.search(
                r"\b(?:sehr|total|extrem|völlig|besonders|wirklich)\b", text, re.I):
            return 0.7
        return DEFAULT_INTENSITY

    @staticmethod
    def response_snapshot(snapshot: Dict, interaction_type: InteractionType,
                          intensity: float = DEFAULT_INTENSITY) -> Dict:
        """Plan the response tone without committing a stream that may be cancelled."""
        if interaction_type not in INTERACTION_MOOD_MAP:
            return snapshot
        target, intensity, confidence = MoodSystem._transition(
            MoodState(snapshot["mood"]), interaction_type, intensity)
        return {**snapshot, "mood": target.value, "modifier": _RESPONSE_HINTS.get(interaction_type, MOOD_PROMPTS[target]),
                "intensity": intensity, "confidence": confidence}

    def update_mood(self, interaction_type: InteractionType, intensity: float = 0.5, *, turn_key: str | None = None) -> MoodState:
        """
        Persist one interaction and its chosen response style.

        for_update=True (issue #7 item 8): two concurrent turns for the same
        user could otherwise both read the same starting state and race to
        compute/commit their own version, silently losing whichever wrote
        first. The row lock held from this SELECT until db.commit() below
        serializes concurrent calls for this user_id - a second call blocks
        here until the first commits, then reads its already-updated state.
        Other users' rows are untouched, so this doesn't serialize across
        users.
        """
        self.last_update_applied = False
        db = SessionLocal()
        try:
            target, applied = self.stage_mood(db, interaction_type, intensity, turn_key)
            db.commit()
            self.last_update_applied = applied
            return target
        finally:
            db.close()

    def stage_mood(self, db, interaction_type, intensity, turn_key):
        """Join the caller's transaction so a response and its unique turn commit together."""
        state = self._get_or_create_state(db, for_update=True)
        # The account row lock spans the lookup, history insert and state
        # change. The unique index also guards against other writers.
        if turn_key:
            previous = db.query(MoodHistoryEntry).filter_by(
                user_id=self.user_id, session_id=self.session_id or 0, turn_key=turn_key
            ).first()
            if previous is not None:
                return MoodState(previous.mood), False
        current_mood = self._effective(state)[0]
        target, strength, confidence = self._transition(current_mood, interaction_type, intensity)
        state.last_session_id = self.session_id
        # Even identical consecutive signals have a new timestamp.
        state.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        state.current_mood = target.value
        state.mood_intensity = strength
        state.confidence = confidence
        state.last_interaction_type = interaction_type.value

        db.add(MoodHistoryEntry(
            user_id=self.user_id, session_id=self.session_id or 0, turn_key=turn_key,
            mood=state.current_mood,
            intensity=state.mood_intensity,
            confidence=state.confidence,
            interaction_type=interaction_type.value,
        ))
        return target, True

    def get_snapshot(self) -> Dict:
        """Schneller Read: Mood, Intensity, Confidence + System-Prompt-Modifier."""
        db = SessionLocal()
        try:
            state = self._get_or_create_state(db)
            mood, strength, confidence, _ = self._effective(state)
            return {
                "mood": mood.value,
                "intensity": strength,
                "confidence": confidence,
                "modifier": MOOD_PROMPTS.get(mood, "Verhalte dich wie gewohnt."),
            }
        finally:
            db.close()

    def get_trait_modifiers(self) -> Dict[str, float]:
        """Hole aktuelle Trait-Modifiers basierend auf Mood."""
        db = SessionLocal()
        try:
            state = self._get_or_create_state(db)
            mood, strength, _, _ = self._effective(state)
            base_modifiers = MOOD_TRAIT_MODIFIERS[mood]
            return {trait: value * strength for trait, value in base_modifiers.items()}
        finally:
            db.close()

    def get_system_prompt_modifier(self) -> str:
        """Generiere System-Prompt Modifier basierend auf Mood."""
        return self.get_snapshot()["modifier"]

    def get_mood_status(self) -> Dict:
        """Hole vollständigen Mood-Status für API (Enhanced mit Confidence + History)."""
        db = SessionLocal()
        try:
            state = self._get_or_create_state(db)
            mood, strength, confidence, interaction = self._effective(state)
            base_modifiers = MOOD_TRAIT_MODIFIERS[mood]
            trait_modifiers = {t: v * strength for t, v in base_modifiers.items()}
            history_size = (
                db.query(MoodHistoryEntry)
                .filter(MoodHistoryEntry.user_id == self.user_id)
                .count()
            )
            recent_count = min(history_size, 10)

            return {
                "current_mood": mood.value,
                "intensity": round(strength, 2),
                "confidence": round(confidence, 2),
                "trait_modifiers": trait_modifiers,
                "last_interaction": interaction,
                "interaction_count": recent_count,
                "history_size": history_size,
                "last_update": state.updated_at.isoformat() if state.updated_at else None,
            }
        finally:
            db.close()

    def get_mood_history(self, limit: int = 10) -> List[Dict]:
        """Hole Mood-History (neueste zuerst)."""
        db = SessionLocal()
        try:
            rows = (
                db.query(MoodHistoryEntry)
                .filter(MoodHistoryEntry.user_id == self.user_id)
                .order_by(MoodHistoryEntry.created_at.desc(), MoodHistoryEntry.id.desc())
                .limit(limit)
                .all()
            )
            return [
                {
                    "mood": entry.mood,
                    "intensity": round(entry.intensity, 2),
                    "confidence": round(entry.confidence, 2),
                    "interaction_type": entry.interaction_type,
                    "timestamp": entry.created_at.isoformat() if entry.created_at else None,
                }
                for entry in rows
            ]
        finally:
            db.close()

    def count_history(self) -> int:
        db = SessionLocal()
        try:
            return (
                db.query(MoodHistoryEntry)
                .filter(MoodHistoryEntry.user_id == self.user_id)
                .count()
            )
        finally:
            db.close()

    def reset_mood(self):
        """Reset Mood zu Neutral (z.B. nach längerer Pause)."""
        db = SessionLocal()
        try:
            state = self._get_or_create_state(db)
            state.last_session_id = None
            state.current_mood = DEFAULT_MOOD.value
            state.mood_intensity = DEFAULT_INTENSITY
            state.confidence = DEFAULT_CONFIDENCE
            state.last_interaction_type = None
            db.commit()
        finally:
            db.close()

    @staticmethod
    def needs_context(message: str) -> bool:
        return needs_cue_context(message) or bool(TEASING.search(speaker_text(message).casefold()))

    @staticmethod
    def detect_interaction_type(message: str, history=None) -> InteractionType:
        """Choose LIARA's response style, not a diagnosis of the speaker."""
        if kind := short_cue(message, history):
            return InteractionType(kind)
        text = speaker_text(message).casefold()
        if not text:
            return InteractionType.NEUTRAL
        if re.search(r"\b(?:bitte sachlich|sachlich bleiben|bleib sachlich|antworte (?:bitte )?sachlich)\b", text):
            return InteractionType.REQUEST_FACTUAL
        if re.search(r"\b(?:keine witze|ohne witze|ich möchte (?:jetzt )?ruhe|bitte ruhig|bleib ruhig)\b", text):
            return InteractionType.REQUEST_CALM
        if re.search(r"\b(?:server|build|dienst|system)\b.{0,50}\b(?:ausgefallen|fehlgeschlagen|abgestürzt)\b", text):
            return InteractionType.WORK_FOCUSED
        signal = tone_signal(text)
        if signal:
            return InteractionType(signal)
        cue = reaction(message, history)
        if cue:
            return InteractionType(cue.interaction)
        if local_reply(message):
            return InteractionType.WORK_FOCUSED
        if TEASING.search(text) and loss_report(text):
            return InteractionType.INCIDENT_CONTEXT
        category = get_sentiment_analyzer().analyze_sentiment(message)["category"]
        if category in (SentimentCategory.ANXIOUS, SentimentCategory.VERY_NEGATIVE):
            return InteractionType.STRESSED_USER
        if re.search(r"\b(?:hilf|hilfe|help|helfen|unterstützung|wie kann ich|brauche rat)\b", text):
            return InteractionType.SEEKING_HELP
        if category == SentimentCategory.NEGATIVE:
            return InteractionType.NEGATIVE_FEEDBACK
        if category == SentimentCategory.CONFUSED or re.search(r"\bproblem\b", text):
            return InteractionType.SEEKING_HELP
        if not text.endswith("?") and re.search(r"\b(?:erledigt|fertig|done|geschafft|abgeschlossen)\b", text):
            return InteractionType.TASK_COMPLETED
        if re.search(r"\b(?:meeting|deadline|projekt|code|review|debuggen|deploye?|implementiere?|analysiere?|prüfe?|test durchführen)\b", text):
            return InteractionType.WORK_FOCUSED
        if category in (SentimentCategory.VERY_POSITIVE, SentimentCategory.POSITIVE, SentimentCategory.EXCITED):
            return InteractionType.POSITIVE_FEEDBACK
        if re.search(r"\b(?:hallo|hi|hey|moin|guten morgen|witz|haha|hihi|lol)\b|[;:]-?[)d]|[😉😂😄]", text):
            return InteractionType.CASUAL_CHAT
        return InteractionType.NEUTRAL


def default_mood_snapshot() -> Dict:
    """
    Statischer Baseline-Snapshot für unauthentifizierte/system-weite Kontexte
    (z.B. /liara/persona), wo es keinen eingeloggten User gibt, dem eine
    Mood zugeordnet werden könnte.
    """
    mood = DEFAULT_MOOD
    return {
        "current_mood": mood.value,
        "intensity": DEFAULT_INTENSITY,
        "confidence": DEFAULT_CONFIDENCE,
        "trait_modifiers": {
            trait: value * DEFAULT_INTENSITY
            for trait, value in MOOD_TRAIT_MODIFIERS[mood].items()
        },
    }
