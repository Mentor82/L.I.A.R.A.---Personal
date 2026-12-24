"""Exercise application entry points affected by Personal's task-only key."""
from unittest.mock import AsyncMock, Mock, patch

import pytest

from tests import test_chat_stream_e2e as stream_fixtures  # existing optional-service test doubles
from services.agents import research_agent, code_agent
from services.agents.agent_registry import AgentRegistry
from services.chat_stream.request_stage import _run_background_context_compaction
from services.context.structured_compactor import StructuredSessionState


@pytest.mark.asyncio
@pytest.mark.parametrize("cluster", [True, False])
@pytest.mark.parametrize("kind", ["research", "code"])
async def test_delegation_selects_task_and_preserves_result(cluster, kind):
    module = research_agent if kind == "research" else code_agent
    cls = "ResearchAgent" if kind == "research" else "CodeAgent"
    agent = Mock(system_prompt="system", run=AsyncMock(return_value={"success": True, "answer": "done"}))
    with patch.object(module, "cluster_configured", return_value=cluster), \
         patch.object(module, cls, return_value=agent) as constructor, \
         patch("services.session_workspace.list_proposals", return_value=[]):
        if kind == "research":
            result = await module.run_delegated_research("question")
        else:
            result = await module.run_delegated_code_task("question", user_id=1, session_id=2)
    assert constructor.call_args.kwargs["model"] == ("task:tool" if cluster else "gpt-oss:120b-cloud")
    assert result == {"answer": "done"}
    agent.run.assert_awaited_once()


def test_agent_list_advertises_effective_cluster_default():
    with patch("services.cluster_info.cluster_configured", return_value=True):
        assert all(a["default_model"] == "task:tool" for a in AgentRegistry.list_agents())


@pytest.mark.asyncio
async def test_background_compaction_does_not_forward_chat_model():
    state = StructuredSessionState()
    turns = [{"role": "user", "content": "remember"}]
    with patch("services.chat_stream.request_stage.load_structured_session_state", return_value=state), \
         patch("services.chat_stream.request_stage.persist_structured_session_state") as persist, \
         patch("services.context.structured_compactor.StructuredCompactor.compact_via_llm", new_callable=AsyncMock, return_value=state) as compact:
        await _run_background_context_compaction(1, turns, state, model="task:tool")
    compact.assert_awaited_once_with(turns, state)
    persist.assert_called_once_with(1, state)


@pytest.mark.parametrize("info", [None, {"available": False}, {
    "available": True, "tasks": ["task:tool", "task:private"], "models": ["gpt-oss:120b-cloud"]}])
def test_model_list_is_task_only_even_when_cluster_unavailable(info):
    from api.routers.chat import get_models

    with patch("services.cluster_info.cluster_configured", return_value=True), \
         patch("services.cluster_info.get_cluster_info", return_value=info), \
         patch("api.routers.chat.parse_ollama_list") as local:
        result = get_models(current_user=Mock())
    local.assert_not_called()
    assert result["models"]
    assert all(m["name"].startswith("task:") for m in result["models"])


def test_liara_v2_model_list_intersects_capabilities_without_changing_status():
    from api.routers.chat import get_models

    allowed = ["task:" + name for name in
               "tool fast json code reason translate judge private summarize".split()]
    excluded = ["task:clef-decision", "task:vision", "task:embed", "task:embed-bge",
                "task:ac1-cloud", "task:future", "task:tool-x", "clef:cloud"]
    info = {"available": True, "tasks": excluded + allowed + allowed}
    with patch("services.cluster_info.cluster_configured", return_value=True), \
         patch("services.cluster_info.get_cluster_info", return_value=info):
        result = get_models(current_user=Mock())
        assert [m["name"] for m in result["models"]] == allowed
        assert result["total_models"] == 9
        assert info["tasks"] == excluded + allowed + allowed
        info["tasks"] = excluded + ["task:private"]
        assert [m["name"] for m in get_models(current_user=Mock())["models"]] == ["task:private"]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["task:clef-decision", "task:embed", "task:fast ", "clef:cloud"])
async def test_invalid_cluster_selection_rejected_before_chat_side_effects(model):
    from fastapi import HTTPException
    from api.routers import chat, chat_streaming

    for module, endpoint, schema in (
        (chat, chat.chat_with_liara, chat.ChatRequest),
        (chat_streaming, chat_streaming.stream_chat, chat_streaming.StreamChatRequest),
    ):
        with patch.object(module, "cluster_configured", return_value=True), pytest.raises(HTTPException) as error:
            await endpoint(schema(message="Hallo", model=model), current_user=Mock(), db=Mock())
        assert error.value.status_code == 400
