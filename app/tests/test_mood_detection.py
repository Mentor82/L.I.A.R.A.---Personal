"""Text tone, interaction and response tone are distinct."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.models import base_models  # noqa: F401 - register users for the foreign key
from api.models.mood_state import UserMoodState, MoodHistoryEntry
from liara_engine.memory import mood_system as mood
from liara_engine.nlp.sentiment_analyzer import get_sentiment_analyzer


@pytest.mark.parametrize("message,category,interaction,target", [
    ("Ich bin traurig 😅, lass uns trotzdem den Plan fertigstellen.", "very_negative", "stressed_user", "supportive"),
    ("Er sagte: „Ich bin wütend.“", "neutral", "neutral", "neutral"),
    ("Du bist doch bestimmt traurig, oder?", "neutral", "neutral", "neutral"),
    ("Nicht, dass ich begeistert wäre", "neutral", "neutral", "neutral"),
    ("Das hast du ja großartig hinbekommen 🙄", "neutral", "neutral", "neutral"),
    ("Super! 🤦🏻‍♂️ Der Server ist wieder ausgefallen.", "neutral", "work_focused", "focused"),
    ("😂 Ich habe gerade einen Fehler gemacht, bitte sachlich bleiben.", "neutral", "request_factual", "focused"),
    ("😂🤭 Na dann darfst du den Test durchführen 😉", "neutral", "work_focused", "focused"),
    ("Ich möchte jetzt Ruhe, keine Witze.", "neutral", "request_calm", "calm"),
    ("Wie funktioniert das?", "neutral", "neutral", "neutral"),
    ("Das funktioniert wieder.", "positive", "positive_feedback", "energetic"),
    ("Ich bin total fertig", "anxious", "stressed_user", "supportive"),
    ("Ich bin nicht zufrieden.", "negative", "negative_feedback", "calm"),
    ("Das war keine gute Antwort.", "negative", "negative_feedback", "calm"),
    ("Meine Kollegin ist gestresst", "neutral", "neutral", "neutral"),
    ("Ich brauche Hilfe!", "neutral", "seeking_help", "supportive"),
    ("Danke!", "positive", "positive_feedback", "energetic"),
    ("😢", "very_negative", "stressed_user", "supportive"),
    ("Ich bin überfordert.", "anxious", "stressed_user", "supportive"),
    ("Ich bin nicht mehr gestresst", "neutral", "neutral", "neutral"),
    ("Kein Stress, kein Problem.", "neutral", "neutral", "neutral"),
    ("Guten Morgen", "neutral", "casual_chat", "playful"),
    ("Gutachten zum Supermarkt", "neutral", "neutral", "neutral"),
    ("Das ist nicht gut!", "negative", "negative_feedback", "calm"),
    ("Danke, aber das funktioniert immer noch nicht!", "negative", "negative_feedback", "calm"),
    ("Das ist nicht schlecht", "neutral", "neutral", "neutral"),
    ("Ich bin verwirrt", "confused", "seeking_help", "supportive"),
    ("Ich verstehe das nicht", "confused", "seeking_help", "supportive"),
    ("Kannst du mir beim Code helfen?", "neutral", "seeking_help", "supportive"),
    ("Projekt abgeschlossen!", "neutral", "task_completed", "energetic"),
    ("Noch nicht erledigt", "neutral", "neutral", "neutral"),
    ("Schon fertig?", "neutral", "neutral", "neutral"),
    ("Prüfe den Code ;)", "neutral", "work_focused", "focused"),
    ("Notiz: Ich bin traurig 😢", "neutral", "neutral", "neutral"),
    ("Im Text steht „Ich habe Angst“", "neutral", "neutral", "neutral"),
    ("Wie spät ist es?", "neutral", "neutral", "neutral"),
    ("Was ist der Luftdruck?", "neutral", "neutral", "neutral"),
    ("!!!", "neutral", "neutral", "neutral"),
    (";)", "neutral", "casual_chat", "playful"),
])
def test_response_tone(message, category, interaction, target):
    analysis = get_sentiment_analyzer().analyze_sentiment(message)
    assert analysis["category"] == category
    if category in ("negative", "very_negative", "anxious"):
        assert analysis["score"] < 0
    if category == "confused":
        assert analysis["score"] == 0 and analysis["emotion_intensity"] > 0
    kind = mood.MoodSystem.detect_interaction_type(message)
    assert kind.value == interaction
    planned = mood.MoodSystem.response_snapshot({"mood": "calm"}, kind)
    assert planned["mood"] == target
    assert planned["modifier"] == mood.MOOD_PROMPTS[mood.MoodState(target)]


def test_no_shared_drafts():
    analyzer = get_sentiment_analyzer()
    analyzer.analyze_sentiment("Danke, mein privater Entwurf")
    assert not hasattr(analyzer, "sentiment_history")


def test_isolated_history_and_reset(monkeypatch):
    engine = create_engine("sqlite://")
    UserMoodState.__table__.create(engine)
    MoodHistoryEntry.__table__.create(engine)
    monkeypatch.setattr(mood, "SessionLocal", sessionmaker(engine))
    first, second = mood.MoodSystem(1), mood.MoodSystem(2)
    for message in ["Danke", "Perfekt", "Ich bin traurig", "Wie spät ist es?", "XYZ"]:
        interaction = first.detect_interaction_type(message)
        planned = first.response_snapshot(first.get_snapshot(), interaction)
        first.update_mood(interaction)
        snapshot = first.get_snapshot()
        assert (snapshot["mood"], snapshot["intensity"]) == (planned["mood"], planned["intensity"])
    assert snapshot["intensity"] == 0.5
    assert first.count_history() == 5
    assert first.get_mood_history(3)[-1]["mood"] == "supportive"
    assert second.count_history() == 0
    first.reset_mood()
    assert first.get_mood_status()["last_interaction"] is None
    engine.dispose()


def test_repetition_and_explicit_style_correction():
    state = {"mood": "neutral"}
    for _ in range(20):
        kind = mood.MoodSystem.detect_interaction_type("😂" * 20)
        strength = mood.MoodSystem.chat_intensity("😂" * 20, kind)
        state = mood.MoodSystem.response_snapshot(state, kind, strength)
        assert state["mood"] == "playful" and state["intensity"] == 0.35
        assert state["confidence"] < 1
    kind = mood.MoodSystem.detect_interaction_type("Bitte keine Witze.")
    assert mood.MoodSystem.response_snapshot(state, kind)["mood"] == "calm"


def test_preview_does_not_store_draft_and_recommendation_respects_request():
    from api.routers.sentiment_router import SentimentAnalyzeRequest, analyze_sentiment, get_history
    result = analyze_sentiment(SentimentAnalyzeRequest(text="Danke! Bitte sachlich bleiben."))
    assert result["category"] == "positive"
    assert result["recommended_mood"] == "focused"
    assert get_history() == {"history": [], "total_analyzed": 0}
