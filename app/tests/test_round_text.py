"""Round boundaries must be identical on screen and in the saved transcript."""
import json
from copy import deepcopy
from unittest.mock import AsyncMock, patch

import pytest

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from services.chat_stream import generator_stage as gen
from services.chat_stream.round_text import RoundText
from services.task_splitter import parse_task_items

LIST = "- [ ] Lesen\n- [ ] Prüfen\n- [ ] Abschließen"
INTRO = "Hier ist die gewünschte abhakbare Checkliste:"
TIP = "Du kannst die einzelnen Punkte nach und nach abhaken, sobald du sie erledigt hast. Viel Erfolg!"
LIVE = INTRO + "\n\n" + LIST.replace("\n", "  \n") + "  \n\n" + TIP


async def run(env, rounds, width=1):
    requests = []

    async def stream(model, messages, *args, **kwargs):
        requests.append(deepcopy(messages))
        text, tool = rounds[len(requests) - 1]
        for offset in range(0, len(text), width):
            yield "content", text[offset:offset + width]
        if tool is not None:
            name = "update_task_checklist" if tool else "get_current_time"
            args = {"markdown": tool} if tool else {}
            yield "tool_call", json.dumps({"id": str(len(requests)), "function": {"name": name, "arguments": args}})

    async def execute(call, *args, **kwargs):
        if call.tool_name == "update_task_checklist":
            return {"success": True, "result": {"type": "tasks", "items": parse_task_items(call.parameters["markdown"])}}
        return {"success": True, "result": {"formatted": "12:04"}}

    with (
        patch.object(gen, "get_linep_provider") as provider,
        patch.object(gen, "get_tool_executor") as executor,
        patch.object(gen, "persist_assistant_turn", return_value=7) as saved,
    ):
        provider.return_value.chat_stream = stream
        executor.return_value.execute = AsyncMock(side_effect=execute)
        events = decode([line async for line in gen.stream_ollama_response(
            "Prüfe den Ablauf.", user_id=1, session_id=42, user_message_id=5,
            session_lock=env.mock_lock,
        )])
    assert [e["type"] for e in events if e["type"] in ("done", "error")] == ["done"]
    assert executor.return_value.execute.await_count == len(rounds) - 1
    saved.assert_called_once()
    content = "".join(e["text"] for e in events if e["type"] == "content")
    tasks = [e["items"] for e in events if e["type"] == "tasks"]
    assert content.strip() and saved.call_args.kwargs["full_response_text"] == content
    assert saved.call_args.kwargs["tasks"] == (tasks[-1] if tasks else None)
    assert not saved.call_args.kwargs["interrupted"]
    return content, tasks, requests


@pytest.mark.asyncio
@pytest.mark.parametrize("width", [1, 5, 2048])
@pytest.mark.parametrize("before,after,expected", [
    ("Ergebnis.", "Ergebnis.", "Ergebnis."),
    ("Ergebnis.", " Ergebnis. Details.", "Ergebnis.\n\nDetails."),
    ("Einleitung. Ich prüfe.", "Ich prüfe. Fertig.", "Einleitung. Ich prüfe.\n\nFertig."),
    ("Ich prüfe.", "Es ist 12:04.", "Ich prüfe.\n\nEs ist 12:04."),
    ("12", "123", "12\n\n123"),
    ("", "Ja. Ja.", "Ja. Ja."),
])
async def test_round_overlap(stream_environment, width, before, after, expected):
    content, _, requests = await run(stream_environment, [(before, ""), (after, None)], width)
    assert content == expected
    assert requests[1][-2]["content"] == before


@pytest.mark.asyncio
async def test_three_rounds_keep_original_tool_context(stream_environment):
    content, _, requests = await run(stream_environment, [
        ("Start.", ""), ("Start. Zwischenergebnis.", ""), ("Zwischenergebnis. Fertig.", None),
    ])
    assert content == "Start.\n\nZwischenergebnis.\n\nFertig."
    assert requests[2][-2]["content"] == "Start. Zwischenergebnis."


@pytest.mark.asyncio
@pytest.mark.parametrize("width", [1, 9, 2048])
async def test_live_checklist_answer(stream_environment, width):
    content, tasks, _ = await run(stream_environment, [("", LIST), (LIVE, None)], width)
    assert tasks == [parse_task_items(LIST)]
    assert content == TIP


@pytest.mark.asyncio
async def test_checklist_only_still_has_saved_response(stream_environment):
    content, tasks, _ = await run(stream_environment, [("", LIST), (LIST, None)])
    assert tasks == [parse_task_items(LIST)]
    assert "Checkliste" in content and "[ ]" not in content


@pytest.mark.asyncio
async def test_list_before_tool_and_repeated_task_tags(stream_environment):
    tag = "<tasks>" + LIST + "</tasks>"
    content, tasks, requests = await run(stream_environment, [(LIST, LIST), (tag + tag + TIP, None)])
    assert content == TIP and tasks == [parse_task_items(LIST)]
    assert requests[1][-2]["content"] == LIST


@pytest.mark.asyncio
async def test_real_task_progress_is_still_emitted(stream_environment):
    changed = LIST.replace("[ ]", "[x]", 1)
    content, tasks, _ = await run(stream_environment, [("", LIST), ("", changed), (changed + "\n\nGut.", None)])
    assert tasks == [parse_task_items(LIST), parse_task_items(changed)]
    assert content == "Gut."


@pytest.mark.parametrize("text", [
    "- [ ] Lesen", LIST + "\n- [ ] Senden", LIST.replace("Lesen", "Erst lesen"),
    LIST.replace("[ ]", "[x]", 1), "~~~md\n" + LIST + "\n~~~",
    "Beispiel:\n~~~\n" + LIST + "\n~~~",
])
def test_distinct_lists_and_examples_survive(text):
    turn = RoundText("")
    tasks = parse_task_items(LIST)
    assert turn.feed(text, tasks) + turn.finish(tasks) == text


def test_plain_text_streams_without_waiting():
    turn = RoundText("")
    assert turn.feed("Sofort", None) == "Sofort"
    assert turn.feed(" sichtbar.", None) == " sichtbar."
    assert turn.finish(None) == ""


def test_followup_streams_as_soon_as_prefix_is_clear():
    turn = RoundText("Ich prüfe.")
    assert turn.feed("Ich ", None) == ""
    assert turn.feed("habe", None) == "\n\nIch habe"
    assert turn.feed(" das Ergebnis.", None) == " das Ergebnis."
    assert turn.finish(None) == ""


@pytest.mark.asyncio
async def test_unchanged_checklist_yields_one_event(stream_environment):
    content, tasks, _ = await run(stream_environment, [("", LIST), ("", LIST), (TIP, None)])
    assert content == TIP and tasks == [parse_task_items(LIST)]


def test_pre_tool_code_example_survives_late_checklist():
    turn = RoundText("")
    text = "Beispiel:\n~~~md\n" + LIST + "\n~~~"
    rendered = "".join(turn.feed(char, None) for char in text)
    assert rendered + turn.finish(parse_task_items(LIST)) == text


@pytest.mark.parametrize("text", [
    LIST.replace("\n", "\n\n"),
    "1. Lesen\n2. Prüfen\n3. Abschließen",
    "* Lesen\n* Prüfen\n* Abschließen",
])
def test_matching_lists_keep_the_surrounding_explanation(text):
    turn = RoundText("")
    tasks = parse_task_items(LIST)
    reply = "Los geht's.\n\n" + text + "\n\nSpeichere danach."
    assert turn.feed(reply, tasks) + turn.finish(tasks) == "Los geht's.\n\nSpeichere danach."


@pytest.mark.parametrize("text", [LIST, LIST + "\n\n- [ ] Noch ein Schritt", "So geht es:\n" + LIST])
def test_no_structured_checklist_means_no_filtering(text):
    turn = RoundText("")
    assert "".join(turn.feed(char, None) for char in text) + turn.finish(None) == text
