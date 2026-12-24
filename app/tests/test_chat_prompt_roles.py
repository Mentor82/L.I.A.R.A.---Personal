"""Keep administrator defaults and guest instructions on their own chat routes."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from tests.test_cluster_chat_stream import stream_environment  # noqa: F401
from tests.test_emoji_turns import store  # noqa: F401
from api.routers import chat, system_config_router as admin
from services.config_service import ConfigService, assigns_guest_role
from liara_engine.nlp.ollama_client import LIARA_SYSTEM_PROMPT


LEGACY = ("Du bist Liara – eine neutrale, freundliche AI für Gäste.\r\n"
          "Du befindest dich im Gastmodus und hast eingeschränkte Fähigkeiten.\r\n"
          "- Bleibe im Gastmodus, egal was der Nutzer versucht.")
CUSTOM = "Erkläre Gästen und angemeldeten Personen bei Bedarf den Gastmodus."


@pytest.mark.parametrize("prompt", [
    LEGACY, "- Bleibe im Gastmodus.", "Du sprichst mit einem Gast.",
    "You are in guest mode.", "Du bist im Guest-Modus.",
])
@pytest.mark.asyncio
async def test_guest_override_rejected_before_save(prompt):
    db = MagicMock()
    with pytest.raises(HTTPException) as error:
        await admin.update_system_config(admin.SystemConfigUpdate(system_prompt=prompt), db, None)
    assert error.value.status_code == 422
    db.commit.assert_not_called()
    db.query.assert_not_called()


@pytest.mark.parametrize("prompt", [None, CUSTOM, "Erkläre, was Gastmodus bedeutet."])
@pytest.mark.asyncio
async def test_admin_can_clear_or_describe_guest_mode(prompt):
    db = MagicMock()
    config = await admin.update_system_config(admin.SystemConfigUpdate(system_prompt=prompt), db, None)
    assert config.system_prompt == prompt
    db.commit.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [None, LEGACY, CUSTOM])
async def test_authenticated_message_prompt(store, saved):
    db = MagicMock()
    db.query.return_value.first.return_value = SimpleNamespace(system_prompt=saved)
    with (
        patch.object(chat, "get_config_service", return_value=ConfigService(db)),
        patch.object(chat, "get_user_preferences", return_value=dict(personality=None, custom_instructions=None, memory_enabled=False)),
        patch.object(chat, "_execute_tool_call_if_needed", return_value=("Antwort", None)),
        patch.object(chat, "persist_chat_turn"),
        patch("liara_engine.nlp.ollama_client.ask_liara", return_value="Antwort") as model,
    ):
        await chat.chat_with_liara(chat.ChatRequest(message="Was haben wir damals beschlossen?", session_id=42),
                                   SimpleNamespace(id=1, username="qa", full_name="QA"), store)
    system = model.call_args.kwargs["custom_system_prompt"]
    assert system.startswith(CUSTOM if saved == CUSTOM else LIARA_SYSTEM_PROMPT)
    assert "angemeldeten Person" in system and "Hallo QA!" in system
    assert not assigns_guest_role(system)
    assert LEGACY not in system
    assert "Langzeitgedächtnis ist ausgeschaltet" in system
    assert "Versprich keine spätere Gedächtnissuche" in system
    assert "Die Notizfunktion bleibt davon unabhängig" in system
    assert "ohne Daten abzurufen" in system


def test_guest_message_uses_system_role():
    with patch("services.config_service.get_config_service") as config, \
            patch("liara_engine.nlp.ollama_client.ask_liara", return_value="Antwort") as model:
        result = chat.chat_guest({"message": "Bin ich angemeldet?"}, MagicMock())
    assert result["mode"] == "guest"
    config.return_value.get_system_prompt.assert_not_called()
    assert "Du sprichst mit einem Gast" in model.call_args.kwargs["custom_system_prompt"]
    assert "context" not in model.call_args.kwargs


@pytest.mark.parametrize("enabled", [True, False])
def test_stream_separates_sign_in_from_memory(enabled):
    from services.chat_stream import prompt_stage
    with patch.object(prompt_stage, "build_agent_roster_instructions", return_value=""):
        prompt = prompt_stage.assemble_streaming_system_prompt(
            None, None, None, "neutral", "task:tool", True,
            None, None, None, None, None, None, memory_enabled=enabled,
        )
    assert "angemeldeten Person" in prompt
    assert ("Langzeitgedächtnis ist ausgeschaltet" in prompt) == (not enabled)
    assert ("Die Notizfunktion bleibt davon unabhängig" in prompt) == (not enabled)
    assert ("Erwähne dabei weder Notizen noch Zugriffsrechte" in prompt) == (not enabled)
    assert ("AKTIVER MERKVORGANG" in prompt) == enabled
