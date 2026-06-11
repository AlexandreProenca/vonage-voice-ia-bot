import asyncio
import base64
import json
from contextlib import AbstractAsyncContextManager
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.audio import VONAGE_FRAME_BYTES
from app.bridge import VoiceBridge
from app.main import create_app
from app.settings import Settings


class FakeOpenAIContext(AbstractAsyncContextManager):
    def __init__(self, socket: "FakeOpenAISocket") -> None:
        self.socket = socket

    async def __aenter__(self) -> "FakeOpenAISocket":
        return self.socket

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        return None


class FakeOpenAISocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.append_seen = asyncio.Event()
        self._event_index = 0

    async def send(self, message: str) -> None:
        payload = json.loads(message)
        self.sent.append(payload)
        if payload["type"] == "input_audio_buffer.append":
            self.append_seen.set()

    def __aiter__(self) -> "FakeOpenAISocket":
        return self

    async def __anext__(self) -> str:
        await self.append_seen.wait()

        if self._event_index == 0:
            self._event_index += 1
            audio = np.arange(480, dtype="<i2").tobytes()
            return json.dumps(
                {
                    "type": "response.output_audio.delta",
                    "delta": base64.b64encode(audio).decode("ascii"),
                }
            )

        if self._event_index == 1:
            self._event_index += 1
            return json.dumps({"type": "input_audio_buffer.speech_started"})

        raise StopAsyncIteration


class FakeVonageWebSocket:
    def __init__(self) -> None:
        self.sent_bytes: list[bytes] = []
        self.sent_text: list[str] = []
        self._messages = asyncio.Queue()
        self._messages.put_nowait({"type": "websocket.receive", "bytes": b"\x01\x00" * 320})

    async def receive(self) -> dict[str, Any]:
        return await self._messages.get()

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def send_text(self, data: str) -> None:
        self.sent_text.append(data)


@pytest.mark.asyncio
async def test_bridge_sends_session_update_audio_append_output_audio_and_clear() -> None:
    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    vonage_socket = FakeVonageWebSocket()
    bridge = VoiceBridge(settings, lambda _: FakeOpenAIContext(openai_socket))

    await bridge.run(vonage_socket)  # type: ignore[arg-type]

    sent_types = [event["type"] for event in openai_socket.sent]
    assert sent_types[0] == "session.update"
    assert "input_audio_buffer.append" in sent_types

    append_event = next(event for event in openai_socket.sent if event["type"] == "input_audio_buffer.append")
    assert len(base64.b64decode(append_event["audio"])) == 960
    assert [len(frame) for frame in vonage_socket.sent_bytes] == [VONAGE_FRAME_BYTES]
    assert json.loads(vonage_socket.sent_text[0]) == {"action": "clear"}


@pytest.mark.asyncio
async def test_bridge_does_not_clear_vonage_when_no_assistant_audio_is_active() -> None:
    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    vonage_socket = FakeVonageWebSocket()
    bridge = VoiceBridge(settings, lambda _: FakeOpenAIContext(openai_socket))

    await bridge._clear_vonage_audio(vonage_socket)  # noqa: SLF001

    assert vonage_socket.sent_text == []


def test_voice_rejects_invalid_token() -> None:
    settings = Settings(openai_api_key="test", vonage_ws_auth_token="shared-secret")
    app = create_app(settings)
    client = TestClient(app)

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/voice", headers={"authorization": "Bearer wrong"}) as websocket:
            websocket.receive_text()

    assert exc_info.value.code == 1008


@pytest.mark.asyncio
async def test_bridge_rejects_mcp_approval_by_default() -> None:
    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    bridge = VoiceBridge(settings, lambda _: FakeOpenAIContext(openai_socket))

    await bridge._handle_conversation_item_done(  # noqa: SLF001
        openai_socket,
        {
            "item": {
                "id": "approval-1",
                "type": "mcp_approval_request",
                "name": "delete_record",
                "arguments": "{}",
            }
        },
    )

    approval = openai_socket.sent[0]
    assert approval["type"] == "conversation.item.create"
    assert approval["item"]["type"] == "mcp_approval_response"
    assert approval["item"]["approval_request_id"] == "approval-1"
    assert approval["item"]["approve"] is False


@pytest.mark.asyncio
async def test_bridge_auto_approves_mcp_approval_when_enabled() -> None:
    settings = Settings(openai_api_key="test", mcp_auto_approve=True)
    openai_socket = FakeOpenAISocket()
    bridge = VoiceBridge(settings, lambda _: FakeOpenAIContext(openai_socket))

    await bridge._handle_conversation_item_done(  # noqa: SLF001
        openai_socket,
        {
            "item": {
                "id": "approval-2",
                "type": "mcp_approval_request",
                "name": "read_record",
                "arguments": "{}",
            }
        },
    )

    assert openai_socket.sent[0]["item"]["approve"] is True
