import asyncio
import base64
import json
import time
from contextlib import AbstractAsyncContextManager
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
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
            # 80ms of 24kHz audio: enough to produce full Vonage frames even
            # with the streaming resampler's filter delay.
            audio = np.arange(1920, dtype="<i2").tobytes()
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
        # Several frames so the streaming resampler's filter delay still leaves
        # audio to append to OpenAI.
        for _ in range(3):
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

    append_events = [event for event in openai_socket.sent if event["type"] == "input_audio_buffer.append"]
    appended_bytes = sum(len(base64.b64decode(event["audio"])) for event in append_events)
    # 3 input frames of 20ms@16kHz resample to at most 3 frames of 20ms@24kHz;
    # the streaming filter delay keeps part of it buffered.
    assert 0 < appended_bytes <= 3 * 960
    assert appended_bytes % 2 == 0
    assert vonage_socket.sent_bytes
    assert all(len(frame) == VONAGE_FRAME_BYTES for frame in vonage_socket.sent_bytes)
    assert json.loads(vonage_socket.sent_text[0]) == {"action": "clear"}


@pytest.mark.asyncio
async def test_bridge_does_not_clear_vonage_when_no_assistant_audio_is_active() -> None:
    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    vonage_socket = FakeVonageWebSocket()
    bridge = VoiceBridge(settings, lambda _: FakeOpenAIContext(openai_socket))

    await bridge._clear_vonage_audio(vonage_socket)  # noqa: SLF001

    assert vonage_socket.sent_text == []


class FailingOpenAISocket:
    """Realtime socket that dies with a connection error mid-session."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    def __aiter__(self) -> "FailingOpenAISocket":
        return self

    async def __anext__(self) -> str:
        raise OSError("connection reset")


class ClosingOpenAISocket:
    """Realtime socket that closes cleanly right after the session starts."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    def __aiter__(self) -> "ClosingOpenAISocket":
        return self

    async def __anext__(self) -> str:
        raise StopAsyncIteration


@pytest.mark.asyncio
async def test_bridge_reconnects_to_openai_after_connection_error() -> None:
    settings = Settings(openai_api_key="test", openai_reconnect_attempts=1)
    sockets = [FailingOpenAISocket(), ClosingOpenAISocket()]
    connections: list[Any] = []

    def connector(_: Settings) -> FakeOpenAIContext:
        socket = sockets[len(connections)]
        connections.append(socket)
        return FakeOpenAIContext(socket)  # type: ignore[arg-type]

    vonage_socket = FakeVonageWebSocket()
    bridge = VoiceBridge(settings, connector)

    await bridge.run(vonage_socket)  # type: ignore[arg-type]

    assert len(connections) == 2
    assert connections[0].sent[0]["type"] == "session.update"
    assert connections[1].sent[0]["type"] == "session.update"


@pytest.mark.asyncio
async def test_bridge_gives_up_after_exhausting_reconnect_attempts() -> None:
    settings = Settings(openai_api_key="test", openai_reconnect_attempts=1)
    connections: list[Any] = []

    def connector(_: Settings) -> FakeOpenAIContext:
        socket = FailingOpenAISocket()
        connections.append(socket)
        return FakeOpenAIContext(socket)  # type: ignore[arg-type]

    vonage_socket = FakeVonageWebSocket()
    bridge = VoiceBridge(settings, connector)

    with pytest.raises(OSError):
        await bridge.run(vonage_socket)  # type: ignore[arg-type]

    assert len(connections) == 2


@pytest.mark.asyncio
async def test_bridge_records_time_to_first_audio_metric() -> None:
    settings = Settings(openai_api_key="test")
    vonage_socket = FakeVonageWebSocket()
    bridge = VoiceBridge(settings, lambda _: FakeOpenAIContext(FakeOpenAISocket()))
    bridge._turn_started_at = time.monotonic() - 0.5  # noqa: SLF001

    before = REGISTRY.get_sample_value("voice_time_to_first_audio_seconds_count") or 0.0
    audio = base64.b64encode(np.zeros(480, dtype="<i2").tobytes()).decode("ascii")
    await bridge._send_audio_to_vonage(  # noqa: SLF001
        vonage_socket,  # type: ignore[arg-type]
        {"type": "response.output_audio.delta", "delta": audio},
    )
    after = REGISTRY.get_sample_value("voice_time_to_first_audio_seconds_count")

    assert after == before + 1
    assert bridge._turn_started_at is None  # noqa: SLF001


def test_voice_rejects_call_over_concurrency_limit() -> None:
    settings = Settings(openai_api_key="test", vonage_ws_auth_token=None, max_concurrent_calls=0)
    app = create_app(settings)
    client = TestClient(app)

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/voice") as websocket:
            websocket.receive_text()

    assert exc_info.value.code == 1013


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


class FakeTransferService:
    def __init__(self, *, enabled: bool = True, fail: bool = False) -> None:
        self.enabled = enabled
        self.fail = fail
        self.transferred: list[str] = []

    async def transfer_to_human(self, call_uuid: str) -> None:
        if self.fail:
            raise RuntimeError("vonage api unavailable")
        self.transferred.append(call_uuid)


def make_transfer_event(name: str = "transfer_to_human") -> dict[str, Any]:
    return {
        "type": "response.output_item.done",
        "item": {
            "id": "item-1",
            "type": "function_call",
            "name": name,
            "call_id": "call-1",
            "arguments": '{"reason": "accident with injuries"}',
        },
    }


@pytest.mark.asyncio
async def test_bridge_transfers_call_on_function_call() -> None:
    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    service = FakeTransferService()
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(openai_socket),
        call_context={"correlation_id": "vonage-uuid-1"},
        transfer_service=service,  # type: ignore[arg-type]
    )

    await bridge._maybe_handle_function_call(openai_socket, make_transfer_event())  # noqa: SLF001

    assert service.transferred == ["vonage-uuid-1"]
    output = openai_socket.sent[0]
    assert output["type"] == "conversation.item.create"
    assert output["item"]["type"] == "function_call_output"
    assert output["item"]["call_id"] == "call-1"
    assert json.loads(output["item"]["output"]) == {"status": "transferring"}
    # No spoken follow-up: Vonage tears the WebSocket leg down right after.
    assert all(event["type"] != "response.create" for event in openai_socket.sent)


@pytest.mark.asyncio
async def test_bridge_reports_failure_when_transfer_service_unavailable() -> None:
    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(openai_socket),
        call_context={"correlation_id": "vonage-uuid-1"},
        transfer_service=None,
    )

    await bridge._maybe_handle_function_call(openai_socket, make_transfer_event())  # noqa: SLF001

    output = openai_socket.sent[0]
    assert json.loads(output["item"]["output"])["status"] == "failed"
    assert openai_socket.sent[1]["type"] == "response.create"


@pytest.mark.asyncio
async def test_bridge_reports_failure_when_transfer_raises() -> None:
    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    service = FakeTransferService(fail=True)
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(openai_socket),
        call_context={"correlation_id": "vonage-uuid-1"},
        transfer_service=service,  # type: ignore[arg-type]
    )

    await bridge._maybe_handle_function_call(openai_socket, make_transfer_event())  # noqa: SLF001

    output = openai_socket.sent[0]
    assert json.loads(output["item"]["output"])["status"] == "failed"
    assert openai_socket.sent[1]["type"] == "response.create"


@pytest.mark.asyncio
async def test_bridge_rejects_unknown_function_call() -> None:
    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(openai_socket),
        transfer_service=FakeTransferService(),  # type: ignore[arg-type]
    )

    await bridge._maybe_handle_function_call(openai_socket, make_transfer_event(name="other_tool"))  # noqa: SLF001

    output = openai_socket.sent[0]
    assert "unknown tool" in json.loads(output["item"]["output"])["error"]
