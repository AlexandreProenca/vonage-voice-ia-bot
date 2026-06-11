from __future__ import annotations

import asyncio
import logging
import os
import re
from collections import Counter
from typing import Any, Optional

from fastapi import WebSocket

from app.mcp_tools import McpConfigError, build_mcp_tools
from app.settings import Settings

logger = logging.getLogger(__name__)


def langsmith_enabled(settings: Settings) -> bool:
    return settings.langsmith_tracing and bool(settings.langsmith_api_key)


def build_call_context(websocket: WebSocket, settings: Settings) -> dict[str, Any]:
    return {
        "correlation_id": websocket.headers.get("correlation_id") or websocket.headers.get("x-correlation-id"),
        "caller": websocket.headers.get("caller") or websocket.headers.get("x-caller"),
        "called": websocket.headers.get("called") or settings.vonage_number,
    }


def safe_call_context(context: dict[str, Any], *, include_pii: bool) -> dict[str, Any]:
    return {
        "correlation_id": context.get("correlation_id") or "unknown",
        "caller": _safe_phone(context.get("caller"), include_pii=include_pii),
        "called": _safe_phone(context.get("called"), include_pii=include_pii),
    }


def create_voice_trace(settings: Settings, call_context: Optional[dict[str, Any]] = None) -> "BaseVoiceTrace":
    if not langsmith_enabled(settings):
        return NoopVoiceTrace()
    try:
        return LangSmithVoiceTrace(settings, call_context or {})
    except Exception:
        logger.exception("LangSmith trace initialization failed; continuing without tracing")
        return NoopVoiceTrace()


# Keeps strong references to fire-and-forget upload tasks so they are not
# garbage-collected before completing.
_webhook_trace_tasks: set["asyncio.Task[None]"] = set()


async def trace_webhook(
    settings: Settings,
    *,
    name: str,
    inputs: dict[str, Any],
    outputs: dict[str, Any],
    metadata: Optional[dict[str, Any]] = None,
) -> None:
    """Schedule a webhook trace upload without blocking the webhook response."""
    if not langsmith_enabled(settings):
        return
    task = asyncio.create_task(
        _trace_webhook_in_background(
            settings, name=name, inputs=inputs, outputs=outputs, metadata=metadata
        )
    )
    _webhook_trace_tasks.add(task)
    task.add_done_callback(_webhook_trace_tasks.discard)


async def _trace_webhook_in_background(
    settings: Settings,
    *,
    name: str,
    inputs: dict[str, Any],
    outputs: dict[str, Any],
    metadata: Optional[dict[str, Any]] = None,
) -> None:
    try:
        await _post_completed_run(settings, name=name, run_type="chain", inputs=inputs, outputs=outputs, metadata=metadata)
    except Exception:
        logger.exception("Failed to send LangSmith webhook trace")


class BaseVoiceTrace:
    async def start(self) -> None:
        pass

    async def end(self, *, status: str, error: Optional[str] = None) -> None:
        pass

    async def record_span(
        self,
        name: str,
        *,
        run_type: str = "chain",
        inputs: Optional[dict[str, Any]] = None,
        outputs: Optional[dict[str, Any]] = None,
        error: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        pass

    def record_vonage_audio(self, *, input_bytes: int, openai_bytes: int) -> None:
        pass

    def record_openai_audio(self, *, input_bytes: int, vonage_bytes: int, frames: int) -> None:
        pass

    def record_openai_event(self, event_type: Optional[str]) -> None:
        pass

    def record_barge_in(self) -> None:
        pass


class NoopVoiceTrace(BaseVoiceTrace):
    pass


class LangSmithVoiceTrace(BaseVoiceTrace):
    """Voice-call trace whose uploads never block the audio path.

    `start`/`record_span` only enqueue work; a single background task performs
    the HTTP uploads. Awaiting LangSmith inline used to stall the audio pump
    for the duration of three HTTP requests per span.
    """

    def __init__(self, settings: Settings, call_context: dict[str, Any]) -> None:
        from langsmith.run_trees import RunTree

        self.settings = settings
        self.call_context = safe_call_context(call_context, include_pii=settings.langsmith_include_pii)
        self.metrics: Counter[str] = Counter()
        self.event_counts: Counter[str] = Counter()
        self._upload_queue: asyncio.Queue[tuple[Any, tuple[Any, ...], dict[str, Any]]] = asyncio.Queue()
        self._uploader: Optional["asyncio.Task[None]"] = None
        self._root = RunTree(
            name="vonage.voice_call",
            run_type="chain",
            project_name=settings.langsmith_project,
            inputs={
                "call": self.call_context,
                "model": settings.openai_realtime_model,
                "voice": settings.openai_voice,
                "mcp": _mcp_summary(settings),
            },
            tags=["vonage", "voice", "openai-realtime"],
            extra={
                "metadata": {
                    "service": "vonage-voice-bot",
                    "public_base_url": settings.public_base_url,
                }
            },
        )

    async def start(self) -> None:
        if self._uploader is None:
            self._uploader = asyncio.create_task(self._upload_loop())
        self._enqueue(self._root.post)

    async def end(self, *, status: str, error: Optional[str] = None) -> None:
        outputs = {
            "status": status,
            "metrics": dict(self.metrics),
            "openai_event_counts": dict(self.event_counts),
        }
        self._enqueue(self._root.end, outputs=outputs, error=error)
        self._enqueue(self._root.patch)
        await self._flush()

    async def record_span(
        self,
        name: str,
        *,
        run_type: str = "chain",
        inputs: Optional[dict[str, Any]] = None,
        outputs: Optional[dict[str, Any]] = None,
        error: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        try:
            child = self._root.create_child(
                name=name,
                run_type=run_type,
                inputs=inputs or {},
                extra={"metadata": metadata or {}},
            )
        except Exception:
            logger.exception("Failed to create LangSmith child span: %s", name)
            return
        self._enqueue(child.post)
        self._enqueue(child.end, outputs=outputs or {}, error=error)
        self._enqueue(child.patch)

    def _enqueue(self, func: Any, *args: Any, **kwargs: Any) -> None:
        self._upload_queue.put_nowait((func, args, kwargs))

    async def _upload_loop(self) -> None:
        while True:
            func, args, kwargs = await self._upload_queue.get()
            try:
                await _safe_to_thread(func, *args, **kwargs)
            except Exception:
                logger.exception("LangSmith trace upload failed")
            finally:
                self._upload_queue.task_done()

    async def _flush(self, timeout: float = 10.0) -> None:
        if self._uploader is None:
            return
        try:
            await asyncio.wait_for(self._upload_queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning(
                "Timed out flushing LangSmith trace queue; %d uploads dropped",
                self._upload_queue.qsize(),
            )
        self._uploader.cancel()
        await asyncio.gather(self._uploader, return_exceptions=True)
        self._uploader = None

    def record_vonage_audio(self, *, input_bytes: int, openai_bytes: int) -> None:
        self.metrics["vonage_audio_chunks"] += 1
        self.metrics["vonage_input_bytes_16khz"] += input_bytes
        self.metrics["openai_input_bytes_24khz"] += openai_bytes

    def record_openai_audio(self, *, input_bytes: int, vonage_bytes: int, frames: int) -> None:
        self.metrics["openai_audio_deltas"] += 1
        self.metrics["openai_output_bytes_24khz"] += input_bytes
        self.metrics["vonage_output_bytes_16khz"] += vonage_bytes
        self.metrics["vonage_output_frames"] += frames

    def record_openai_event(self, event_type: Optional[str]) -> None:
        if event_type:
            self.event_counts[event_type] += 1

    def record_barge_in(self) -> None:
        self.metrics["barge_in_events"] += 1


async def _post_completed_run(
    settings: Settings,
    *,
    name: str,
    run_type: str,
    inputs: dict[str, Any],
    outputs: dict[str, Any],
    metadata: Optional[dict[str, Any]] = None,
) -> None:
    from langsmith.run_trees import RunTree

    run = RunTree(
        name=name,
        run_type=run_type,
        project_name=settings.langsmith_project,
        inputs=inputs,
        outputs=outputs,
        tags=["vonage", "voice", "webhook"],
        extra={"metadata": metadata or {}},
    )
    await _safe_to_thread(run.post)
    await _safe_to_thread(run.end, outputs=outputs)
    await _safe_to_thread(run.patch)


async def _safe_to_thread(func: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return await asyncio.to_thread(func, *args, **kwargs)
    except AttributeError:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: func(*args, **kwargs))


def _safe_phone(value: Any, *, include_pii: bool) -> Optional[str]:
    if not value:
        return None
    text = str(value)
    if include_pii:
        return text
    digits = re.sub(r"\D+", "", text)
    if not digits:
        return "redacted"
    return f"***{digits[-4:]}"


def _mcp_summary(settings: Settings) -> dict[str, Any]:
    try:
        tools = build_mcp_tools(settings.mcp_servers)
    except McpConfigError as exc:
        return {"configured": bool(settings.mcp_servers), "error": str(exc)}
    return {
        "configured": bool(tools),
        "server_count": len(tools),
        "server_labels": [tool.get("server_label") for tool in tools],
        "tool_choice": settings.mcp_tool_choice,
        "auto_approve": settings.mcp_auto_approve,
    }
