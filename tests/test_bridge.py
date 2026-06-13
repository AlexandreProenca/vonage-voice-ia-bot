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


@pytest.mark.asyncio
async def test_bridge_records_mcp_tool_usage_in_registry() -> None:
    from app.call_registry import CallRegistry

    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "vonage-uuid-1", "from": "a", "to": "b", "status": "answered"})
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(openai_socket),
        call_context={"correlation_id": "vonage-uuid-1"},
        call_registry=registry,
    )

    await bridge._handle_conversation_item_done(  # noqa: SLF001
        openai_socket,
        {"item": {"id": "mcp-1", "type": "mcp_call", "name": "geocode_address", "server_label": "osrm"}},
    )
    await bridge._handle_conversation_item_done(  # noqa: SLF001
        openai_socket,
        {"item": {"id": "mcp-2", "type": "mcp_call", "name": "send_whatsapp", "error": "boom"}},
    )

    tools = {tool["name"]: tool for tool in registry.snapshot()["tools"]}
    assert tools["geocode_address"]["count"] == 1
    assert tools["send_whatsapp"]["failed"] == 1
    assert registry.active["vonage-uuid-1"].tools == {"geocode_address": 1, "send_whatsapp": 1}


@pytest.mark.asyncio
async def test_bridge_records_transfer_tool_usage_in_registry() -> None:
    from app.call_registry import CallRegistry

    settings = Settings(openai_api_key="test")
    openai_socket = FakeOpenAISocket()
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "vonage-uuid-1", "from": "a", "to": "b", "status": "answered"})
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(openai_socket),
        call_context={"correlation_id": "vonage-uuid-1"},
        transfer_service=FakeTransferService(),  # type: ignore[arg-type]
        call_registry=registry,
    )

    await bridge._maybe_handle_function_call(openai_socket, make_transfer_event())  # noqa: SLF001

    record = registry.active["vonage-uuid-1"]
    assert record.transferred
    assert record.tools == {"transfer_to_human": 1}
    assert registry.snapshot()["tools"][0]["name"] == "transfer_to_human"


class FakeMemory:
    enabled = True

    def __init__(self, context: str = "") -> None:
        self.context = context
        self.appended: list[tuple] = []

    async def append_message(self, caller, role, text, call_uuid=None) -> None:
        self.appended.append((caller, role, text, call_uuid))

    async def build_context_instructions(self, caller) -> str:
        return self.context


class ScriptedOpenAISocket:
    def __init__(self, events: list[dict]) -> None:
        self.sent: list[dict[str, Any]] = []
        self._events = list(events)

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    def __aiter__(self) -> "ScriptedOpenAISocket":
        return self

    async def __anext__(self) -> str:
        if not self._events:
            raise StopAsyncIteration
        return json.dumps(self._events.pop(0))


@pytest.mark.asyncio
async def test_bridge_stores_transcripts_in_memory() -> None:
    settings = Settings(openai_api_key="test")
    memory = FakeMemory()
    socket = ScriptedOpenAISocket(
        [
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "I need a tow"},
            {"type": "response.output_audio_transcript.done", "transcript": "Sure, where are you?"},
        ]
    )
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(socket),  # type: ignore[arg-type]
        call_context={"correlation_id": "u1", "caller": "17815010100"},
        memory=memory,  # type: ignore[arg-type]
    )
    vonage_socket = FakeVonageWebSocket()

    await bridge._openai_to_vonage(socket, vonage_socket)  # noqa: SLF001
    await asyncio.sleep(0)  # let fire-and-forget memory tasks run

    assert ("17815010100", "user", "I need a tow", "u1") in memory.appended
    assert ("17815010100", "assistant", "Sure, where are you?", "u1") in memory.appended


@pytest.mark.asyncio
async def test_bridge_injects_memory_context_into_session() -> None:
    settings = Settings(openai_api_key="test")
    memory = FakeMemory(context="\n\n## Conversation Memory\nuser: My name is Carlos")
    socket = ScriptedOpenAISocket([])
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(socket),  # type: ignore[arg-type]
        call_context={"correlation_id": "u1", "caller": "17815010100"},
        memory=memory,  # type: ignore[arg-type]
    )
    vonage_socket = FakeVonageWebSocket()

    await bridge.run(vonage_socket)  # type: ignore[arg-type]

    session_update = socket.sent[0]
    assert session_update["type"] == "session.update"
    assert "My name is Carlos" in session_update["session"]["instructions"]


@pytest.mark.asyncio
async def test_bridge_records_token_usage_from_response_done() -> None:
    from app.call_registry import CallRegistry

    settings = Settings(openai_api_key="test")
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "vonage-uuid-1", "from": "a", "to": "b", "status": "answered"})
    socket = ScriptedOpenAISocket(
        [
            {
                "type": "response.done",
                "response": {
                    "status": "completed",
                    "usage": {"input_tokens": 120, "output_tokens": 80, "total_tokens": 200},
                },
            }
        ]
    )
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(socket),  # type: ignore[arg-type]
        call_context={"correlation_id": "vonage-uuid-1"},
        call_registry=registry,
    )

    await bridge._openai_to_vonage(socket, FakeVonageWebSocket())  # noqa: SLF001

    record = registry.active["vonage-uuid-1"]
    assert (record.input_tokens, record.output_tokens, record.total_tokens) == (120, 80, 200)


@pytest.mark.asyncio
async def test_bridge_records_transcription_usage_from_event() -> None:
    from app.call_registry import CallRegistry

    settings = Settings(openai_api_key="test")
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "vonage-uuid-1", "from": "a", "to": "b", "status": "answered"})
    socket = ScriptedOpenAISocket(
        [
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": "hello",
                "usage": {"type": "tokens", "input_tokens": 500, "output_tokens": 20},
            }
        ]
    )
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(socket),  # type: ignore[arg-type]
        call_context={"correlation_id": "vonage-uuid-1"},
        call_registry=registry,
    )

    await bridge._openai_to_vonage(socket, FakeVonageWebSocket())  # noqa: SLF001

    record = registry.active["vonage-uuid-1"]
    assert record.transcription_input_tokens == 500
    assert record.transcription_output_tokens == 20
    assert record.cost_usd == pytest.approx((500 * 3.0 + 20 * 5.0) / 1e6)


@pytest.mark.asyncio
async def test_bridge_captures_call_metadata_from_connected_event_and_transfers() -> None:
    settings = Settings(openai_api_key="test")
    service = FakeTransferService()
    openai_socket = ScriptedOpenAISocket([make_transfer_event()])
    vonage_socket = FakeVonageWebSocket()
    # Vonage sends the NCCO headers in the first text frame, not HTTP headers.
    vonage_socket._messages = asyncio.Queue()  # noqa: SLF001
    vonage_socket._messages.put_nowait(  # noqa: SLF001
        {
            "type": "websocket.receive",
            "text": json.dumps(
                {
                    "event": "websocket:connected",
                    "correlation_id": "vonage-inbound-uuid",
                    "caller": "17815010100",
                    "called": "17607090100",
                    "content-type": "audio/l16;rate=16000",
                }
            ),
        }
    )
    vonage_socket._messages.put_nowait({"type": "websocket.disconnect"})  # noqa: SLF001

    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(openai_socket),  # type: ignore[arg-type]
        call_context={"correlation_id": None, "caller": None, "called": None},
        transfer_service=service,  # type: ignore[arg-type]
    )

    await bridge.run(vonage_socket)  # type: ignore[arg-type]

    assert bridge.call_context["correlation_id"] == "vonage-inbound-uuid"
    assert bridge.call_context["caller"] == "17815010100"
    assert service.transferred == ["vonage-inbound-uuid"]


def make_end_call_event() -> dict[str, Any]:
    return {
        "type": "response.output_item.done",
        "item": {
            "id": "item-9",
            "type": "function_call",
            "name": "end_call",
            "call_id": "call-9",
            "arguments": '{"reason": "dispatch confirmed"}',
        },
    }


@pytest.mark.asyncio
async def test_bridge_ends_call_after_goodbye_audio(monkeypatch) -> None:
    import app.bridge as bridge_module

    monkeypatch.setattr(bridge_module, "END_CALL_GRACE_SECONDS", 0.01)
    settings = Settings(openai_api_key="test")
    socket = ScriptedOpenAISocket(
        [
            make_end_call_event(),
            {"type": "response.done", "response": {"status": "completed"}},
            # must never be processed: the bridge ends the call first
            {"type": "input_audio_buffer.speech_started"},
        ]
    )
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(socket),  # type: ignore[arg-type]
        call_context={"correlation_id": "u1"},
    )
    vonage_socket = FakeVonageWebSocket()

    await bridge.run(vonage_socket)  # type: ignore[arg-type]

    assert bridge._call_ended  # noqa: SLF001
    outputs = [e for e in socket.sent if e["type"] == "conversation.item.create"]
    assert json.loads(outputs[0]["item"]["output"]) == {"status": "ending"}
    # no reconnect: a single session.update means the bridge did not retry
    assert sum(1 for e in socket.sent if e["type"] == "session.update") == 1


@pytest.mark.asyncio
async def test_bridge_records_end_call_tool_usage() -> None:
    from app.call_registry import CallRegistry

    settings = Settings(openai_api_key="test")
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})
    socket = ScriptedOpenAISocket([])
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(socket),  # type: ignore[arg-type]
        call_context={"correlation_id": "u1"},
        call_registry=registry,
    )

    await bridge._maybe_handle_function_call(socket, make_end_call_event())  # noqa: SLF001

    assert bridge._end_call_requested  # noqa: SLF001
    assert registry.active["u1"].tools == {"end_call": 1}


@pytest.mark.asyncio
async def test_drain_memory_tasks_waits_for_pending_writes() -> None:
    settings = Settings(openai_api_key="test")
    memory = FakeMemory()
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(FakeOpenAISocket()),
        call_context={"correlation_id": "u1", "caller": "17815010100"},
        memory=memory,  # type: ignore[arg-type]
    )

    bridge._remember(role="user", text="remember me")  # noqa: SLF001
    # create_task scheduled the write but it has not run yet (no await point)
    assert memory.appended == []

    await bridge._drain_memory_tasks()  # noqa: SLF001

    assert ("17815010100", "user", "remember me", "u1") in memory.appended
    assert not bridge._memory_tasks  # noqa: SLF001 — drained set is empty


@pytest.mark.asyncio
async def test_run_drains_memory_before_returning() -> None:
    settings = Settings(openai_api_key="test")
    memory = FakeMemory()
    socket = ScriptedOpenAISocket(
        [{"type": "conversation.item.input_audio_transcription.completed", "transcript": "hello there"}]
    )
    bridge = VoiceBridge(
        settings,
        lambda _: FakeOpenAIContext(socket),  # type: ignore[arg-type]
        call_context={"correlation_id": "u1", "caller": "17815010100"},
        memory=memory,  # type: ignore[arg-type]
    )

    await bridge.run(FakeVonageWebSocket())  # type: ignore[arg-type]

    # the user transcript write completed before run() returned
    assert any(text == "hello there" for _, _, text, _ in memory.appended)
