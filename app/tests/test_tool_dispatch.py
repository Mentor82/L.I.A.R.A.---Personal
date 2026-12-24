"""Regression tests at the model/executor boundary."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import store  # noqa: F401
from tests.test_agent_cluster import CALL, cluster, make_agent  # noqa: F401
from api.routers import chat
from services.chat_stream import generator_stage as gen
from services.tool_dispatch import InvalidToolCall, ToolDispatch

CLOCK = {"id": "time-1", "function": {"name": "get_current_time", "arguments": {}}}
HIDDEN = {"id": "search-1", "function": {"name": "web_search", "arguments": {"query": "test"}}}
RAW = '{"tool":"get_current_time","parameters":{}}'
XML = f"<tool_call>{RAW}</tool_call>"
FENCE = "```"


async def run_stream(env, rounds):
    requests = []

    async def stream(model, messages, *args, tools=None):
        requests.append(list(messages))
        assert "web_search" not in {t["function"]["name"] for t in tools or []}
        for item in rounds[len(requests) - 1]:
            if isinstance(item, dict):
                yield "tool_call", json.dumps(item)
            else:
                for char in item:
                    yield "content", char

    with (patch.object(gen, "get_linep_provider") as provider,
          patch.object(gen, "get_tool_executor") as executor,
          patch.object(gen, "persist_assistant_turn", return_value=7)):
        provider.return_value.chat_stream = stream
        execute = executor.return_value.execute = AsyncMock(return_value={"success": True, "result": {}})
        events = decode([line async for line in gen.stream_ollama_response(
            "Wie spät ist es?", user_id=1, session_id=42, user_message_id=5, session_lock=env.mock_lock,
        )])
    return requests, execute.await_count, events


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    RAW, "Beispiel: " + RAW, "Beispiel: " + XML, XML + " ist ein Beispiel.",
    f"{FENCE}xml\n{XML}\n{FENCE}", "<function>get_current_time()</function>",
    XML + XML, "<tool_call>[]</tool_call>", '<tool_call>{"tool":"get_current_time","parameters":[]}</tool_call>',
])
async def test_examples_are_literal_in_both_chat_modes(stream_environment, text):
    with patch.object(chat, "get_tool_executor") as executor:
        assert await chat._execute_tool_call_if_needed(
            text, 1, "Beispiel", frozenset({"get_current_time"})
        ) == (text, None)
    executor.assert_not_called()
    requests, count, events = await run_stream(stream_environment, [[text]])
    assert count == 0 and len(requests) == 1
    assert "".join(e["text"] for e in events if e["type"] == "content") == text


@pytest.mark.asyncio
async def test_normal_chat_checks_offer_before_dispatch():
    with patch.object(chat, "get_tool_executor") as executor:
        execute = executor.return_value.execute = AsyncMock(return_value={"success": True})
        _, result = await chat._execute_tool_call_if_needed(XML, 1, "Zeit", frozenset())
        assert not result["success"]
        execute.assert_not_awaited()
        _, result = await chat._execute_tool_call_if_needed(XML, 1, "Zeit", frozenset({"get_current_time"}))
        assert result["success"]
        execute.assert_awaited_once()
        assert execute.await_args.args[0].tool_name == "get_current_time"


@pytest.mark.asyncio
@pytest.mark.parametrize("frames", [[CLOCK, CLOCK], [XML, CLOCK], [CLOCK, XML], [XML]])
async def test_one_call_and_one_result(stream_environment, frames):
    requests, count, events = await run_stream(stream_environment, [frames, ["Fertig."]])
    assert count == 1 and len(requests) == 2
    assert len(requests[1][-2]["tool_calls"]) == 1
    if CLOCK in frames:
        assert requests[1][-1]["tool_call_id"] == CLOCK["id"]
    assert "".join(e["text"] for e in events if e["type"] == "content") == "Fertig."


@pytest.mark.asyncio
@pytest.mark.parametrize("frames", [
    [HIDDEN], [XML.replace("get_current_time", "web_search")], [CLOCK, HIDDEN],
    [CLOCK, dict(CLOCK, function={"name": "get_current_time", "arguments": {"timezone": "UTC"}})],
    [dict(CLOCK, function={"name": "get_current_time", "arguments": []})],
])
async def test_invalid_batch_cannot_start_execution(stream_environment, frames):
    requests, count, events = await run_stream(stream_environment, [frames])
    assert count == 0 and len(requests) == 1
    assert events[-1]["error"]["error_type"] == "invalid_tool_call"


@pytest.mark.asyncio
async def test_id_replay_across_model_rounds(stream_environment):
    _, count, events = await run_stream(stream_environment, [[CLOCK], [CLOCK]])
    assert count == 1 and events[-1]["error"]["error_type"] == "invalid_tool_call"


def test_idless_calls_deduplicate_per_round_and_different_ids_stay_distinct():
    dispatch = ToolDispatch()
    other = dict(CLOCK, id="time-2")
    first = {"function": {"name": "get_current_time", "arguments": {"a": 1, "b": 2}}}
    second = {"function": {"name": "get_current_time", "arguments": {"b": 2, "a": 1}}}
    assert dispatch.prepare([first, second], [CLOCK]) == [first]
    assert dispatch.prepare([second], [CLOCK]) == [second]
    assert dispatch.prepare([{"function": CLOCK["function"]}, CLOCK, other], [CLOCK]) == [CLOCK, other]
    with pytest.raises(InvalidToolCall):
        dispatch.prepare([CLOCK], [CLOCK])
    assert ToolDispatch().prepare([CLOCK], [CLOCK]) == [CLOCK]


@pytest.mark.asyncio
async def test_hub_checks_offered_tools_and_repeated_ids(cluster):
    agent = make_agent()
    agent.execute_tool = AsyncMock(return_value=5)
    cluster.chat_message_sync.side_effect = [
        {"tool_calls": [CALL, CALL]}, {"content": "5"}, {"tool_calls": [CALL, CLOCK]},
    ]
    assert (await agent.run("Addiere"))["success"]
    assert not (await agent.run("Andere Aufgabe"))["success"]
    agent.execute_tool.assert_awaited_once_with("add", {"a": 2, "b": 3})


def test_hub_text_protocol_cannot_execute_an_example():
    agent = make_agent()
    xml = '<tool_call>{"name":"add","arguments":{"a":2,"b":3}}</tool_call>'
    assert agent._parse_llm_response("Gedanke: Rechnen\n" + xml)["type"] == "tool_call"
    for text in ["Beispiel: " + xml, "<final_answer>" + xml + "</final_answer>", xml + " als Beispiel"]:
        assert agent._parse_llm_response(text)["type"] == "final_answer"


@pytest.mark.asyncio
async def test_new_id_allows_followup_in_next_round(stream_environment):
    later = dict(CLOCK, id="time-2")
    requests, count, events = await run_stream(stream_environment, [[CLOCK], [later], ["Fertig."]])
    assert count == 2
    assert [m["tool_call_id"] for m in requests[-1] if m["role"] == "tool"] == ["time-1", "time-2"]
    assert sum(e["type"] == "done" for e in events) == 1


@pytest.mark.asyncio
async def test_xml_cannot_add_another_tool_to_native_call(stream_environment):
    xml = XML.replace("get_current_time", "list_notes")
    requests, count, _ = await run_stream(stream_environment, [[xml, CLOCK], ["Fertig."]])
    assert count == 1
    assert requests[1][-2]["tool_calls"] == [CLOCK]


def test_normal_chat_prompt_excludes_hidden_tools():
    prompt = chat._get_tool_aware_system_prompt()
    assert "• get_current_time(" in prompt
    assert "• web_search(" not in prompt
    assert "• workspace_propose_change(" not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("final", ["Es ist 12:47:25 Uhr.", XML])
async def test_normal_chat_finishes_after_one_clock_call(store, stream_environment, final):
    user = SimpleNamespace(id=1, username="qa", full_name="QA")
    request = chat.ChatRequest(message="Wie spät ist es in Tokio?", session_id=42)
    with (
        patch.object(chat, "get_user_preferences", return_value=dict(personality=None, custom_instructions=None)),
        patch.object(chat, "get_config_service") as config,
        patch.object(chat, "get_tool_executor") as executor,
        patch.object(chat, "persist_chat_turn") as persisted,
        patch("liara_engine.nlp.ollama_client.ask_liara", side_effect=[XML, final]) as ask,
    ):
        config.return_value.get_system_prompt.return_value = ""
        execute = executor.return_value.execute = AsyncMock(return_value={
            "success": True, "tool": "get_current_time", "result": {"formatted": "12:47:25"},
        })
        result = await chat.chat_with_liara(request, user, store)
    execute.assert_awaited_once()
    first, last = ask.call_args_list
    assert "• get_current_time(" in first.kwargs["custom_system_prompt"]
    assert "• get_current_time(" not in last.kwargs["custom_system_prompt"]
    assert request.message in last.kwargs["context"]
    assert "12:47:25" in last.kwargs["message"]
    assert "12:47:25" in result.response and "<tool_call>" not in result.response
    assert persisted.call_args.args[4] == result.response


@pytest.mark.asyncio
async def test_mixed_clock_rejected_batch_never_reaches_history(store, monkeypatch, caplog):
    import logging
    from services import recall_shadow

    caplog.set_level(logging.INFO, logger=recall_shadow.__name__)
    monkeypatch.setattr(recall_shadow.settings, "recall_shadow_enabled", True)
    monkeypatch.setattr(recall_shadow.settings, "clef_shadow_enabled", True)
    monkeypatch.setattr(recall_shadow.settings, "clef_chat_shadow_enabled", True)
    user = SimpleNamespace(id=1, username="qa", full_name="QA")
    request = chat.ChatRequest(message="Wie spät ist es und was war unser Treffpunkt?", session_id=42)
    batch = XML + '\n\n<tool_call>{"tool":"search_memory","parameters":{"query":"Treffpunkt"}}</tool_call>'
    with (
        patch.object(chat, "get_user_preferences", return_value=dict(
            personality=None, custom_instructions="Meine Zeitzone ist Asia/Tokyo", memory_enabled=True)),
        patch.object(chat, "get_config_service") as config,
        patch.object(chat, "get_tool_executor") as executor,
        patch.object(chat, "persist_chat_turn") as persisted,
        patch("liara_engine.nlp.ollama_client.ask_liara", return_value=batch) as ask,
    ):
        config.return_value.get_system_prompt.return_value = ""
        result = await chat.chat_with_liara(request, user, store)
    executor.assert_not_called()
    ask.assert_called_once()
    assert "Asia/Tokyo" in result.response and "Treffpunkt" in result.response
    assert "tool_call" not in result.response and "search_memory" not in result.response
    assert persisted.call_args.args[4] == result.response
    assert "policy=allow need=ambiguous reason=mixed_clock history=empty" in caplog.text


@pytest.mark.parametrize("reply", [XML + XML, "Moment ... " + XML, "<tool_call>{", "</TOOL_CALL>"])
def test_invalid_tool_reply_is_not_a_final_answer(reply):
    from services.chat_tool_reply import safe_reply

    assert "tool_call" not in safe_reply(reply, "Hallo").lower()
    assert safe_reply(reply, "Zeige ein Beispiel für tool_call") == reply
    assert "12:34" in safe_reply(reply, "Wie spät ist es?", {
        "success": True, "tool": "get_current_time", "result": {"formatted": "12:34"},
    })
