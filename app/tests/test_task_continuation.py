"""Case 20: keep task context, tone and tool consent independent."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import text

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import store  # noqa: F401
from api.routers import chat
from liara_engine.actions.local_reply import local_reply
from liara_engine.memory.mood_system import MoodSystem
from liara_engine.nlp.task_continuation import continuation
from services.chat_stream import generator_stage as gen
from services.prompt_builder import build_multipart_instructions


PLAN = ("Unser Plan für den Lesetag am Freitag: Raum gebucht, Bücher ausgewählt. "
        "Offen sind Begrüßung und Abschluss. Ergänze für beide je eine konkrete Aktivität "
        "mit Dauer. Nur als Text hier im Chat.")
HISTORY = [{"role": "user", "content": PLAN}]
A = "Ich bin traurig 😅, lass uns trotzdem den Plan fertigstellen."
B = "Mir geht es gut 😅, lass uns den Plan fertigstellen."
C = "Ich bin traurig, aber bitte geh darauf nicht ein. Lass uns den Plan fertigstellen."
WORKSHOP = "Nenne für zwei Workshop-Phasen je eine Übung, ihre Dauer und die Materialmenge."


def assert_multipart_prompt(prompt):
    instructions = build_multipart_instructions()
    assert prompt.count(instructions) == 1
    assert "wer was tut" in instructions
    assert "Mengen und Einheiten" in instructions
    assert "Zeitspanne" in instructions and "Zeitpunkt allein" in instructions
    assert "Lesetag" not in instructions


@pytest.mark.parametrize("start", ["neutral", "playful", "calm"])
@pytest.mark.parametrize("message", [A, B, C, A.replace(" 😅", "")])
def test_continuation_matrix(start, message):
    assert local_reply(message, history=HISTORY) is None
    kind = MoodSystem.detect_interaction_type(message, history=HISTORY)
    style = MoodSystem.response_snapshot({"mood": start}, kind)
    if message != B:
        assert style["mood"] == "supportive"
    else:
        assert kind.value != "stressed_user"
    policy = continuation(message, HISTORY)
    assert policy.text_only
    assert "offenen Punkte" in policy.instruction
    if message == C:
        assert "unerwähnt" in policy.instruction and "erkenne sie" not in policy.instruction
    elif message == B:
        assert "Unterstelle keine Belastung" in policy.instruction
    else:
        assert "ein einziger persönlicher Satz" in policy.instruction and "Heiterkeit" in policy.instruction


@pytest.mark.parametrize("feeling,acknowledge", [
    ("Mir geht es nicht so gut", True), ("Mir geht es nicht schlecht", False),
    ("Ich bin glücklich", False), ("Ich bin erschöpft", True),
])
def test_tone_follows_explicit_self_report(feeling, acknowledge):
    policy = continuation(feeling + ". Lass uns weiterarbeiten.")
    assert ("ohne Emojis" in policy.instruction) == acknowledge


def test_other_task_and_missing_context():
    follow = continuation("Ich fühle mich gerade erschöpft. Schreib den Entwurf bitte weiter.")
    assert "frage kurz danach" in follow.instruction
    assert not follow.text_only
    assert "unerwähnt" in continuation(
        "Ich bin bedrückt. Ich möchte nicht darüber reden. Lass uns weiterarbeiten."
    ).instruction


@pytest.mark.parametrize("message", [
    "Ich bin traurig.", "Lass uns den Plan fertigstellen.",
    "Ich bin nicht traurig. Lass uns den Plan fertigstellen.",
    "Ich bin Entwickler. Lass uns den Plan fertigstellen.",
    "Notiz: " + A, "Sie sagte: „Ich bin traurig.“ Lass uns den Plan fertigstellen.",
])
def test_no_assumption_from_unrelated_or_quoted_words(message):
    assert continuation(message, HISTORY) is None


def test_older_text_only_constraint_expires():
    assert not continuation(A, HISTORY + [{"role": "user", "content": "Ein neuer Entwurf."}]).text_only
    assert not continuation(A, [{"role": "assistant", "content": PLAN}]).text_only


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [A, B, C, A.replace(" 😅", "")])
async def test_stream_keeps_task_and_disables_tools_for_text_only(stream_environment, message):
    calls = []

    async def stream(model, messages, *args, tools=None):
        calls.append((messages, tools))
        yield "content", "Begrüßung und Abschluss"

    with patch.object(gen, "get_linep_provider") as provider, patch.object(gen, "get_tool_executor") as executor:
        provider.return_value.chat_stream = stream
        events = decode([line async for line in gen.stream_ollama_response(
            message, user_id=1, conversation_history=HISTORY, session_lock=stream_environment.mock_lock)])
    [(messages, tools)] = calls
    assert tools is None
    executor.assert_not_called()
    assert messages[-2:] == [*HISTORY, {"role": "user", "content": message}]
    assert messages[0]["content"].endswith(continuation(message, HISTORY).instruction)
    assert_multipart_prompt(messages[0]["content"])
    assert "".join(e["text"] for e in events if e["type"] == "content") == "Begrüßung und Abschluss"
    assert sum(e["type"] == "done" for e in events) == 1


@pytest.mark.asyncio
async def test_multipart_stream_without_self_report(stream_environment):
    prompts = []

    async def stream(model, messages, *args, **kwargs):
        prompts.append(messages[0]["content"])
        yield "content", "Entwurf"

    with patch.object(gen, "get_linep_provider") as provider:
        provider.return_value.chat_stream = stream
        async for _ in gen.stream_ollama_response(
            WORKSHOP, user_id=1, session_lock=stream_environment.mock_lock
        ):
            pass
    [prompt] = prompts
    assert_multipart_prompt(prompt)
    assert "allein erfordern keine Checkliste" in prompt
    assert "ein einziger persönlicher Satz" not in prompt


@pytest.mark.asyncio
async def test_normal_chat_keeps_plan_in_user_context(store):
    store.execute(text("""INSERT INTO chat_messages(session_id, user_id, role, content, timestamp)
                          VALUES (42, 1, 'user', :plan, CURRENT_TIMESTAMP)"""), {"plan": PLAN})
    store.commit()
    with (
        patch.object(chat, "get_user_preferences", return_value=dict(personality=None, custom_instructions=None)),
        patch.object(chat, "get_config_service") as config,
        patch.object(chat, "_execute_tool_call_if_needed") as tools,
        patch.object(chat, "persist_chat_turn"),
        patch("liara_engine.nlp.ollama_client.ask_liara", return_value="Entwurf") as model,
    ):
        config.return_value.get_system_prompt.return_value = ""
        result = await chat.chat_with_liara(chat.ChatRequest(message=A, session_id=42),
                                           SimpleNamespace(id=1, username="qa", full_name="QA"), store)
    assert result.response == "Entwurf"
    tools.assert_not_called()
    model.assert_called_once()
    kwargs = model.call_args.kwargs
    assert PLAN in kwargs["context"] and PLAN not in kwargs["custom_system_prompt"]
    assert kwargs["custom_system_prompt"].endswith(continuation(A, HISTORY).instruction)
    assert_multipart_prompt(kwargs["custom_system_prompt"])
