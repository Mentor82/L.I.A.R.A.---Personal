"""Regression tests for buffered model output at transport boundaries."""

import json

import pytest

from services.chat_stream.response_blocks import ResponseBlocks, ResponseState


@pytest.mark.asyncio
@pytest.mark.parametrize("linep", [True, False])
@pytest.mark.parametrize("width", [1, 7, 1024])
async def test_split_blocks_and_buffered_suffix(linep, width):
    tool = '<tool_call>{"tool":"lookup","parameters":{"id":3}}</tool_call>'
    reply = (
        "<think>Plan</think>Start"
        "<tasks>- [x] Schritt</tasks>"
        "<factcheck>- [bestätigt] Aussage</factcheck>"
        "<workspace_artifact>Titel: Liste\nInhalt</workspace_artifact>"
        + tool + "Ende"
    )
    state = ResponseState()
    calls, content, events = [], [], []
    blocks = ResponseBlocks(state, content.append, None, None, linep_calls=calls if linep else None)
    for offset in range(0, len(reply), width):
        async for event in blocks.feed(reply[offset:offset + width]):
            events.append(json.loads(event[6:]))
    async for event in blocks.flush():
        events.append(json.loads(event[6:]))

    assert state.thinking == "Plan"
    assert "".join(e["text"] for e in events if e["type"] == "thinking") == "Plan"
    tasks, facts, artifact = [e for e in events if e["type"] != "thinking"]
    assert tasks["items"] == state.tasks == [{"id": "step-0", "label": "Schritt", "done": True}]
    assert facts["items"][0]["label"] == "Aussage"
    assert artifact["title"] == "Liste"
    assert artifact["content"] == "Inhalt"
    assert "".join(content) == ("StartEnde" if linep else "Start" + tool + "Ende")
    assert calls == ([{"function": {"name": "lookup", "arguments": {"id": 3}}}] if linep else [])
