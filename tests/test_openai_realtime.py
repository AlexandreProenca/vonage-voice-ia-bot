import json

import pytest

from app.openai_realtime import initialize_realtime_session
from app.settings import Settings


class CaptureSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    def __aiter__(self) -> "CaptureSocket":
        return self


@pytest.mark.asyncio
async def test_initialize_realtime_session_includes_mcp_tools() -> None:
    socket = CaptureSocket()
    settings = Settings(
        openai_api_key="test",
        mcp_servers=json.dumps(
            [
                {
                    "server_label": "openai_docs",
                    "server_url": "https://developers.openai.com/mcp",
                    "allowed_tools": ["search_openai_docs", "fetch_openai_doc"],
                    "require_approval": "never",
                }
            ]
        ),
    )

    await initialize_realtime_session(socket, settings)

    session = socket.sent[0]["session"]
    assert session["tool_choice"] == "auto"
    assert session["tools"][0] == {
        "type": "mcp",
        "server_label": "openai_docs",
        "server_url": "https://developers.openai.com/mcp",
        "allowed_tools": ["search_openai_docs", "fetch_openai_doc"],
        "require_approval": "never",
    }
    # the hang-up tool is always available to the agent
    assert session["tools"][-1]["name"] == "end_call"


@pytest.mark.asyncio
async def test_initialize_realtime_session_enables_input_transcription() -> None:
    socket = CaptureSocket()
    settings = Settings(openai_api_key="test")

    await initialize_realtime_session(socket, settings)

    session = socket.sent[0]["session"]
    assert session["audio"]["input"]["transcription"] == {"model": "gpt-4o-mini-transcribe"}


@pytest.mark.asyncio
async def test_initialize_realtime_session_appends_extra_instructions() -> None:
    socket = CaptureSocket()
    settings = Settings(openai_api_key="test")

    await initialize_realtime_session(socket, settings, extra_instructions="\n\nEXTRA CONTEXT")

    session = socket.sent[0]["session"]
    assert session["instructions"].endswith("EXTRA CONTEXT")


def test_settings_resolve_provider_specifics() -> None:
    openai_settings = Settings(openai_api_key="sk-test")
    assert openai_settings.realtime_url().startswith("wss://api.openai.com/v1/realtime?model=gpt-realtime")
    assert openai_settings.realtime_api_key() == "sk-test"
    assert openai_settings.realtime_voice() == "marin"
    assert "per_minute" not in openai_settings.realtime_pricing()

    xai_settings = Settings(openai_api_key="sk-test", xai_api_key="xai-test", llm_provider="xai")
    assert xai_settings.realtime_url() == "wss://api.x.ai/v1/realtime?model=grok-voice-think-fast-1.0"
    assert xai_settings.realtime_api_key() == "xai-test"
    assert xai_settings.realtime_voice() == "ara"
    assert xai_settings.realtime_pricing()["per_minute"] == 0.05


@pytest.mark.asyncio
async def test_initialize_realtime_session_for_xai_uses_server_vad_and_grok_voice() -> None:
    socket = CaptureSocket()
    settings = Settings(openai_api_key="test", xai_api_key="xai-test", llm_provider="xai")

    await initialize_realtime_session(socket, settings)

    session = socket.sent[0]["session"]
    assert session["audio"]["input"]["turn_detection"]["type"] == "server_vad"
    assert session["audio"]["input"]["transcription"] == {}
    assert session["audio"]["output"]["voice"] == "ara"
    assert "reasoning" not in session


@pytest.mark.asyncio
async def test_initialize_realtime_session_uses_runtime_agent_prompt() -> None:
    socket = CaptureSocket()
    settings = Settings(openai_api_key="test")
    settings.agent_prompt = "You are a custom test agent. Greet briefly and stop."

    await initialize_realtime_session(socket, settings, extra_instructions="\n\nMEMORY")

    instructions = socket.sent[0]["session"]["instructions"]
    assert instructions.startswith("You are a custom test agent.")
    assert instructions.endswith("MEMORY")
