from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, Optional, Union

import websockets.exceptions
from fastapi import WebSocket

from app import metrics
from app.audio import (
    OPENAI_SAMPLE_RATE,
    VONAGE_SAMPLE_RATE,
    PcmFrameChunker,
    StreamingResampler,
)
from app.call_control import CallTransferService
from app.call_registry import CallRegistry
from app.memory import ConversationMemory
from app.observability import BaseVoiceTrace, create_voice_trace
from app.openai_realtime import (
    END_CALL_TOOL_NAME,
    TRANSFER_TOOL_NAME,
    RealtimeSocket,
    initialize_realtime_session,
)
from app.settings import Settings

logger = logging.getLogger(__name__)

OpenAIConnector = Callable[[Settings], AbstractAsyncContextManager[RealtimeSocket]]

# After the agent requests end_call, time for Vonage to play out the buffered
# goodbye audio before the WebSocket leg is dropped.
END_CALL_GRACE_SECONDS = 2.5

# Failures of the OpenAI leg that should not drop the caller: the bridge
# reconnects and starts a fresh Realtime session within the same call.
RECONNECTABLE_ERRORS: tuple[type[BaseException], ...] = (
    websockets.exceptions.WebSocketException,
    OSError,
    asyncio.TimeoutError,
)


class VoiceBridge:
    def __init__(
        self,
        settings: Settings,
        openai_connector: OpenAIConnector,
        *,
        call_context: Optional[dict[str, Any]] = None,
        trace: Optional[BaseVoiceTrace] = None,
        transfer_service: Optional[CallTransferService] = None,
        call_registry: Optional[CallRegistry] = None,
        memory: Optional[ConversationMemory] = None,
    ) -> None:
        self.settings = settings
        self.openai_connector = openai_connector
        self.call_context = call_context or {}
        self.transfer_service = transfer_service
        self.call_registry = call_registry
        self.memory = memory
        self._memory_tasks: set[asyncio.Task[None]] = set()
        self.output_chunker = PcmFrameChunker()
        self.input_resampler = StreamingResampler(VONAGE_SAMPLE_RATE, OPENAI_SAMPLE_RATE)
        self.output_resampler = StreamingResampler(OPENAI_SAMPLE_RATE, VONAGE_SAMPLE_RATE)
        self.trace = trace or create_voice_trace(settings, call_context)
        self._assistant_audio_active = False
        self._turn_started_at: Optional[float] = None
        self._initial_messages: list[dict[str, Any]] = []
        self._end_call_requested = False
        self._call_ended = False

    async def run(self, vonage_ws: WebSocket) -> None:
        await self.trace.start()
        try:
            await self._capture_call_metadata(vonage_ws)
            await self._run_with_reconnect(vonage_ws)
            await self._drain_memory_tasks()
            await self.trace.end(status="completed")
        except BaseException as exc:
            # BaseException so CancelledError (e.g. call duration timeout)
            # still flushes the trace and stops the uploader task.
            await self._drain_memory_tasks()
            await self.trace.end(status="error", error=str(exc) or exc.__class__.__name__)
            raise

    async def _drain_memory_tasks(self) -> None:
        """Waits for in-flight Redis writes so the last turns of the call are
        not lost when the bridge tears down (tasks would otherwise be GC'd)."""
        if not self._memory_tasks:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*self._memory_tasks, return_exceptions=True),
                timeout=3,
            )
        except asyncio.TimeoutError:
            logger.warning("Conversation memory writes did not drain within 3s")

    async def _run_with_reconnect(self, vonage_ws: WebSocket) -> None:
        attempts_left = max(self.settings.openai_reconnect_attempts, 0)
        while True:
            try:
                ended_by = await self._run_openai_session(vonage_ws)
            except RECONNECTABLE_ERRORS as exc:
                if attempts_left <= 0:
                    raise
                attempts_left -= 1
                logger.warning(
                    "OpenAI session failed (%s); reconnecting (%d attempts left)",
                    exc,
                    attempts_left,
                )
                await self._prepare_for_reconnect(reason=str(exc) or exc.__class__.__name__, attempts_left=attempts_left)
                continue

            if ended_by == "vonage" or self._call_ended:
                return
            # OpenAI closed the socket cleanly (e.g. session duration limit)
            # while the caller is still connected.
            if attempts_left <= 0:
                logger.warning("OpenAI session ended with no reconnect attempts left; ending call")
                return
            attempts_left -= 1
            logger.info("OpenAI session ended; reconnecting (%d attempts left)", attempts_left)
            await self._prepare_for_reconnect(reason="openai_session_ended", attempts_left=attempts_left)

    async def _run_openai_session(self, vonage_ws: WebSocket) -> str:
        connect_started = time.monotonic()
        # Fetched on every (re)connect: a mid-call reconnect replays what was
        # already said, so the fresh OpenAI session keeps the conversation.
        extra_instructions = ""
        if self.memory and self.memory.enabled:
            extra_instructions = await self.memory.build_context_instructions(
                self.call_context.get("caller")
            )
        async with self.openai_connector(self.settings) as openai_ws:
            await initialize_realtime_session(openai_ws, self.settings, extra_instructions)
            metrics.OPENAI_CONNECT_SECONDS.observe(time.monotonic() - connect_started)
            await self.trace.record_span(
                "openai.realtime.session_update",
                run_type="llm",
                inputs={
                    "model": self.settings.realtime_model(),
                    "voice": self.settings.realtime_voice(),
                    "mcp_configured": bool(self.settings.mcp_servers),
                },
                outputs={"sent": True},
            )

            vonage_task = asyncio.create_task(self._vonage_to_openai(vonage_ws, openai_ws))
            openai_task = asyncio.create_task(self._openai_to_vonage(openai_ws, vonage_ws))
            done, pending = await asyncio.wait(
                {vonage_task, openai_task},
                return_when=asyncio.FIRST_COMPLETED,
            )

            for task in pending:
                task.cancel()

            await asyncio.gather(*pending, return_exceptions=True)

            for task in done:
                exc = task.exception()
                if exc:
                    raise exc

            return "vonage" if vonage_task in done else "openai"

    async def _prepare_for_reconnect(self, *, reason: str, attempts_left: int) -> None:
        metrics.OPENAI_RECONNECTS_TOTAL.inc()
        self.input_resampler.reset()
        self.output_resampler.reset()
        self.output_chunker.clear()
        self._assistant_audio_active = False
        self._turn_started_at = None
        await self.trace.record_span(
            "openai.realtime.reconnect",
            inputs={"reason": reason},
            outputs={"attempts_left": attempts_left},
        )

    async def _capture_call_metadata(self, vonage_ws: WebSocket) -> None:
        """Reads Vonage's first message before opening the OpenAI session.

        Vonage delivers the NCCO endpoint headers (correlation_id, caller,
        called) in the first websocket:connected text frame — not as HTTP
        headers. The call transfer needs the correlation_id (inbound leg uuid)
        and the memory context needs the caller number. The consumed message
        is buffered and replayed by _vonage_to_openai.
        """
        try:
            message = await asyncio.wait_for(vonage_ws.receive(), timeout=3)
        except asyncio.TimeoutError:
            logger.warning("No initial Vonage message within 3s; continuing without call metadata")
            return
        self._initial_messages.append(message)
        text = message.get("text")
        if text is not None:
            self._handle_vonage_text(text)

    async def _vonage_to_openai(self, vonage_ws: WebSocket, openai_ws: RealtimeSocket) -> None:
        while self._initial_messages:
            if not await self._handle_vonage_message(self._initial_messages.pop(0), openai_ws):
                return
        while True:
            message = await vonage_ws.receive()
            if not await self._handle_vonage_message(message, openai_ws):
                return

    async def _handle_vonage_message(self, message: dict[str, Any], openai_ws: RealtimeSocket) -> bool:
        if message.get("type") == "websocket.disconnect":
            logger.info("Vonage WebSocket disconnected")
            return False

        audio = message.get("bytes")
        if audio is not None:
            await self._send_audio_to_openai(openai_ws, audio)
            return True

        text = message.get("text")
        if text is not None:
            self._handle_vonage_text(text)
        return True

    def _handle_vonage_text(self, text: str) -> None:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            logger.info("Vonage text message: %s", text)
            return
        logger.info("Vonage control event: %s", payload)
        if payload.get("event") == "websocket:connected":
            for key in ("correlation_id", "caller", "called"):
                value = payload.get(key)
                if value and not self.call_context.get(key):
                    self.call_context[key] = value

    async def _send_audio_to_openai(self, openai_ws: RealtimeSocket, audio: bytes) -> None:
        pcm24 = self.input_resampler.process(audio)
        if not pcm24:
            return
        self.trace.record_vonage_audio(input_bytes=len(audio), openai_bytes=len(pcm24))

        await openai_ws.send(
            json.dumps(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm24).decode("ascii"),
                }
            )
        )

    async def _openai_to_vonage(self, openai_ws: RealtimeSocket, vonage_ws: WebSocket) -> None:
        async for raw_event in openai_ws:
            event = self._parse_openai_event(raw_event)
            if event is None:
                continue

            event_type = event.get("type")
            self.trace.record_openai_event(event_type)
            if event_type == "input_audio_buffer.speech_stopped":
                # Anchor for time-to-first-audio: the caller just went silent.
                self._turn_started_at = time.monotonic()
            if event_type == "response.output_audio.delta":
                await self._send_audio_to_vonage(vonage_ws, event)
            elif event_type == "input_audio_buffer.speech_started":
                await self._clear_vonage_audio(vonage_ws)
            elif event_type == "response.output_audio_transcript.done":
                self._log_openai_lifecycle_event(event)
                self._remember(role="assistant", text=event.get("transcript"))
            elif event_type == "conversation.item.input_audio_transcription.completed":
                self._remember(role="user", text=event.get("transcript"))
                if self.call_registry:
                    usage = event.get("usage") or {}
                    if usage:
                        self.call_registry.record_transcription_usage(
                            self.call_context.get("correlation_id"), usage
                        )
            elif event_type in {
                "input_audio_buffer.speech_stopped",
                "input_audio_buffer.committed",
                "input_audio_buffer.timeout_triggered",
                "response.created",
            }:
                self._log_openai_lifecycle_event(event)
            elif event_type == "conversation.item.done":
                await self._handle_conversation_item_done(openai_ws, event)
            elif event_type == "response.output_item.done":
                await self._maybe_handle_function_call(openai_ws, event)
            elif event_type and event_type.startswith("mcp_list_tools."):
                await self._log_mcp_list_tools_event(event)
            elif event_type and event_type.startswith("response.mcp_call"):
                await self._log_mcp_call_event(event)
            elif event_type in {"response.output_audio.done", "response.done"}:
                self._log_openai_lifecycle_event(event)
                await self._flush_vonage_audio(vonage_ws)
                self._assistant_audio_active = False
                if event_type == "response.done":
                    if self.call_registry:
                        usage = (event.get("response") or {}).get("usage") or {}
                        if usage:
                            self.call_registry.record_usage(
                                self.call_context.get("correlation_id"), usage
                            )
                    if self._end_call_requested:
                        # Goodbye audio is fully sent; let Vonage play it out,
                        # then end the call by closing this leg.
                        await asyncio.sleep(END_CALL_GRACE_SECONDS)
                        logger.info("Ending call at agent request")
                        self._call_ended = True
                        return
            elif event_type == "error":
                metrics.OPENAI_ERROR_EVENTS_TOTAL.inc()
                logger.error("OpenAI Realtime error: %s", event.get("error", event))

    async def _send_audio_to_vonage(self, vonage_ws: WebSocket, event: dict[str, Any]) -> None:
        delta = event.get("delta")
        if not delta:
            return

        if self._turn_started_at is not None:
            metrics.TIME_TO_FIRST_AUDIO_SECONDS.observe(time.monotonic() - self._turn_started_at)
            self._turn_started_at = None

        pcm24 = base64.b64decode(delta)
        pcm16 = self.output_resampler.process(pcm24)
        frame_count = 0
        self._assistant_audio_active = True
        for frame in self.output_chunker.push(pcm16):
            frame_count += 1
            await vonage_ws.send_bytes(frame)
        self.trace.record_openai_audio(input_bytes=len(pcm24), vonage_bytes=len(pcm16), frames=frame_count)

    async def _flush_vonage_audio(self, vonage_ws: WebSocket) -> None:
        tail = self.output_resampler.flush()
        if tail:
            for frame in self.output_chunker.push(tail):
                await vonage_ws.send_bytes(frame)
        for frame in self.output_chunker.flush(pad=True):
            await vonage_ws.send_bytes(frame)

    async def _clear_vonage_audio(self, vonage_ws: WebSocket) -> None:
        self._log_openai_lifecycle_event({"type": "input_audio_buffer.speech_started"})
        if not self._assistant_audio_active and self.output_chunker.pending_bytes == 0:
            return
        self.output_chunker.clear()
        self.output_resampler.reset()
        self._assistant_audio_active = False
        metrics.BARGE_INS_TOTAL.inc()
        self.trace.record_barge_in()
        await vonage_ws.send_text(json.dumps({"action": "clear"}))

    def _remember(self, *, role: str, text: Optional[str]) -> None:
        if not text:
            return
        # Persisted to Postgres with the call record at completion (no hot-path
        # I/O); independent of Redis being configured.
        if self.call_registry:
            self.call_registry.record_transcript(self.call_context.get("correlation_id"), role, text)

        if not self.memory or not self.memory.enabled:
            return
        # Fire and forget: a slow Redis must not stall the audio event loop.
        task = asyncio.create_task(
            self.memory.append_message(
                self.call_context.get("caller"),
                role,
                text,
                call_uuid=self.call_context.get("correlation_id"),
            )
        )
        self._memory_tasks.add(task)
        task.add_done_callback(self._memory_tasks.discard)

    async def _maybe_handle_function_call(self, openai_ws: RealtimeSocket, event: dict[str, Any]) -> None:
        item = event.get("item") or {}
        if item.get("type") != "function_call":
            return

        name = item.get("name")
        call_id = item.get("call_id")
        if name == TRANSFER_TOOL_NAME:
            await self._handle_transfer_request(openai_ws, call_id, item.get("arguments"))
            return
        if name == END_CALL_TOOL_NAME:
            await self._handle_end_call_request(openai_ws, call_id, item.get("arguments"))
            return

        logger.warning("Unknown function call from model: %s", name)
        await self._send_function_output(
            openai_ws, call_id, {"status": "failed", "error": f"unknown tool: {name}"}, respond=True
        )

    async def _handle_end_call_request(
        self, openai_ws: RealtimeSocket, call_id: Optional[str], raw_arguments: Optional[str]
    ) -> None:
        reason = ""
        if raw_arguments:
            try:
                reason = json.loads(raw_arguments).get("reason", "")
            except (json.JSONDecodeError, AttributeError):
                reason = raw_arguments
        logger.info("Agent requested end of call (reason: %s)", reason)
        self._end_call_requested = True
        if self.call_registry:
            self.call_registry.record_tool_call(
                END_CALL_TOOL_NAME, call_uuid=self.call_context.get("correlation_id")
            )
        await self.trace.record_span(
            "vonage.end_call",
            run_type="tool",
            inputs={"reason": reason},
            outputs={"status": "ending"},
        )
        await self._send_function_output(openai_ws, call_id, {"status": "ending"}, respond=False)

    async def _handle_transfer_request(
        self, openai_ws: RealtimeSocket, call_id: Optional[str], raw_arguments: Optional[str]
    ) -> None:
        reason = ""
        if raw_arguments:
            try:
                reason = json.loads(raw_arguments).get("reason", "")
            except (json.JSONDecodeError, AttributeError):
                reason = raw_arguments

        vonage_uuid = self.call_context.get("correlation_id")
        if not self.transfer_service or not self.transfer_service.enabled or not vonage_uuid:
            logger.error(
                "Transfer requested but unavailable (service_enabled=%s, vonage_uuid=%s)",
                bool(self.transfer_service and self.transfer_service.enabled),
                vonage_uuid,
            )
            metrics.CALL_TRANSFERS_TOTAL.labels(status="unavailable").inc()
            await self._send_function_output(
                openai_ws,
                call_id,
                {"status": "failed", "error": "transfer is not available; apologize and offer the main phone number"},
                respond=True,
            )
            return

        try:
            await self.transfer_service.transfer_to_human(vonage_uuid)
        except Exception as exc:
            logger.exception("Call transfer to human operator failed")
            metrics.CALL_TRANSFERS_TOTAL.labels(status="failed").inc()
            if self.call_registry:
                self.call_registry.record_tool_call(
                    TRANSFER_TOOL_NAME, status="failed", call_uuid=vonage_uuid
                )
            await self.trace.record_span(
                "vonage.transfer_call",
                run_type="tool",
                inputs={"reason": reason},
                outputs={"status": "failed"},
                error=str(exc) or exc.__class__.__name__,
            )
            await self._send_function_output(
                openai_ws,
                call_id,
                {"status": "failed", "error": "transfer failed; apologize and offer the main phone number"},
                respond=True,
            )
            return

        logger.info("Call %s transferred to human operator (reason: %s)", vonage_uuid, reason)
        metrics.CALL_TRANSFERS_TOTAL.labels(status="completed").inc()
        if self.call_registry:
            self.call_registry.mark_transferred(vonage_uuid, reason)
            self.call_registry.record_tool_call(TRANSFER_TOOL_NAME, call_uuid=vonage_uuid)
        await self.trace.record_span(
            "vonage.transfer_call",
            run_type="tool",
            inputs={"reason": reason},
            outputs={"status": "completed"},
        )
        # Vonage is about to tear down this WebSocket leg; close out the
        # function call but do not request another spoken response.
        await self._send_function_output(openai_ws, call_id, {"status": "transferring"}, respond=False)

    async def _send_function_output(
        self, openai_ws: RealtimeSocket, call_id: Optional[str], payload: dict[str, Any], *, respond: bool
    ) -> None:
        if not call_id:
            return
        await openai_ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": json.dumps(payload),
                    },
                }
            )
        )
        if respond:
            await openai_ws.send(json.dumps({"type": "response.create"}))

    async def _handle_conversation_item_done(self, openai_ws: RealtimeSocket, event: dict[str, Any]) -> None:
        item = event.get("item") or {}
        item_type = item.get("type")

        if item_type == "mcp_call":
            name = item.get("name") or "mcp_call"
            status = "failed" if item.get("error") else "completed"
            logger.info("MCP tool executed: %s on %s (%s)", name, item.get("server_label"), status)
            if self.call_registry:
                self.call_registry.record_tool_call(
                    name,
                    status=status,
                    call_uuid=self.call_context.get("correlation_id"),
                    item_id=item.get("id"),
                )
            return

        if item_type == "mcp_list_tools":
            tools = item.get("tools") or []
            names = [tool.get("name") for tool in tools if isinstance(tool, dict) and tool.get("name")]
            logger.info("MCP tools ready on %s: %s", item.get("server_label"), ", ".join(names))
            await self.trace.record_span(
                "mcp.list_tools",
                run_type="tool",
                inputs={"server_label": item.get("server_label")},
                outputs={"tool_count": len(names), "tools": names},
            )
            return

        if item_type == "mcp_approval_request":
            await self.trace.record_span(
                "mcp.approval_request",
                run_type="tool",
                inputs={"name": item.get("name"), "server_label": item.get("server_label")},
                outputs={"auto_approve": self.settings.mcp_auto_approve},
            )
            await self._respond_to_mcp_approval(openai_ws, item)

    async def _respond_to_mcp_approval(self, openai_ws: RealtimeSocket, item: dict[str, Any]) -> None:
        approval_request_id = item.get("id") or item.get("approval_request_id")
        if not approval_request_id:
            logger.warning("MCP approval request without id: %s", item)
            return

        approve = self.settings.mcp_auto_approve
        response_item: dict[str, Any] = {
            "id": f"mcp_approval_{approval_request_id}",
            "type": "mcp_approval_response",
            "approval_request_id": approval_request_id,
            "approve": approve,
        }
        if not approve:
            response_item["reason"] = "MCP_AUTO_APPROVE is disabled for this voice agent."

        await openai_ws.send(json.dumps({"type": "conversation.item.create", "item": response_item}))

    async def _log_mcp_list_tools_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == "mcp_list_tools.failed":
            logger.error("MCP tool listing failed: %s", event)
            await self.trace.record_span(
                "mcp.list_tools",
                run_type="tool",
                inputs={"item_id": event.get("item_id")},
                outputs={"status": "failed"},
                error="mcp_list_tools.failed",
            )
        else:
            logger.info("MCP tool listing event: %s item_id=%s", event_type, event.get("item_id"))

    async def _log_mcp_call_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == "response.mcp_call.failed":
            metrics.MCP_CALLS_TOTAL.labels(status="failed").inc()
            logger.error("MCP tool call failed: %s", event)
            await self.trace.record_span(
                "mcp.call",
                run_type="tool",
                inputs={"item_id": event.get("item_id")},
                outputs={"status": "failed"},
                error="response.mcp_call.failed",
            )
        else:
            logger.info("MCP tool call event: %s item_id=%s", event_type, event.get("item_id"))
            if event_type == "response.mcp_call.completed":
                metrics.MCP_CALLS_TOTAL.labels(status="completed").inc()
                await self.trace.record_span(
                    "mcp.call",
                    run_type="tool",
                    inputs={"item_id": event.get("item_id")},
                    outputs={"status": "completed"},
                )

    def _log_openai_lifecycle_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == "response.done":
            response = event.get("response") or {}
            status_details = response.get("status_details") or {}
            logger.info(
                "OpenAI event: %s status=%s reason=%s",
                event_type,
                response.get("status"),
                status_details.get("reason") or status_details.get("type"),
            )
            return

        if event_type == "response.output_audio_transcript.done":
            logger.info(
                "OpenAI event: %s response_id=%s transcript_chars=%s",
                event_type,
                event.get("response_id"),
                len(event.get("transcript") or ""),
            )
            return

        logger.info(
            "OpenAI event: %s response_id=%s item_id=%s",
            event_type,
            event.get("response_id"),
            event.get("item_id"),
        )

    def _parse_openai_event(self, raw_event: Union[str, bytes]) -> Optional[dict[str, Any]]:
        if isinstance(raw_event, bytes):
            raw_event = raw_event.decode("utf-8")
        try:
            return json.loads(raw_event)
        except json.JSONDecodeError:
            logger.warning("Ignoring non-JSON OpenAI event: %s", raw_event)
            return None
