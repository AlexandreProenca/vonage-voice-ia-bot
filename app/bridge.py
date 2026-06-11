from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, Optional, Union

from fastapi import WebSocket

from app.audio import PcmFrameChunker, openai_to_vonage_pcm, vonage_to_openai_pcm
from app.openai_realtime import RealtimeSocket, initialize_realtime_session
from app.settings import Settings

logger = logging.getLogger(__name__)

OpenAIConnector = Callable[[Settings], AbstractAsyncContextManager[RealtimeSocket]]


class VoiceBridge:
    def __init__(self, settings: Settings, openai_connector: OpenAIConnector) -> None:
        self.settings = settings
        self.openai_connector = openai_connector
        self.output_chunker = PcmFrameChunker()

    async def run(self, vonage_ws: WebSocket) -> None:
        async with self.openai_connector(self.settings) as openai_ws:
            await initialize_realtime_session(openai_ws, self.settings)

            tasks = [
                asyncio.create_task(self._vonage_to_openai(vonage_ws, openai_ws)),
                asyncio.create_task(self._openai_to_vonage(openai_ws, vonage_ws)),
            ]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

            for task in pending:
                task.cancel()

            await asyncio.gather(*pending, return_exceptions=True)

            for task in done:
                exc = task.exception()
                if exc:
                    raise exc

    async def _vonage_to_openai(self, vonage_ws: WebSocket, openai_ws: RealtimeSocket) -> None:
        while True:
            message = await vonage_ws.receive()
            message_type = message.get("type")

            if message_type == "websocket.disconnect":
                logger.info("Vonage WebSocket disconnected")
                return

            audio = message.get("bytes")
            if audio is not None:
                await self._send_audio_to_openai(openai_ws, audio)
                continue

            text = message.get("text")
            if text is not None:
                self._log_vonage_control_message(text)

    async def _send_audio_to_openai(self, openai_ws: RealtimeSocket, audio: bytes) -> None:
        pcm24 = vonage_to_openai_pcm(audio)
        if not pcm24:
            return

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
            if event_type == "response.output_audio.delta":
                await self._send_audio_to_vonage(vonage_ws, event)
            elif event_type == "input_audio_buffer.speech_started":
                await self._clear_vonage_audio(vonage_ws)
            elif event_type in {"response.output_audio.done", "response.done"}:
                await self._flush_vonage_audio(vonage_ws)
            elif event_type == "error":
                logger.error("OpenAI Realtime error: %s", event.get("error", event))

    async def _send_audio_to_vonage(self, vonage_ws: WebSocket, event: dict[str, Any]) -> None:
        delta = event.get("delta")
        if not delta:
            return

        pcm24 = base64.b64decode(delta)
        pcm16 = openai_to_vonage_pcm(pcm24)
        for frame in self.output_chunker.push(pcm16):
            await vonage_ws.send_bytes(frame)

    async def _flush_vonage_audio(self, vonage_ws: WebSocket) -> None:
        for frame in self.output_chunker.flush(pad=True):
            await vonage_ws.send_bytes(frame)

    async def _clear_vonage_audio(self, vonage_ws: WebSocket) -> None:
        self.output_chunker.clear()
        await vonage_ws.send_text(json.dumps({"action": "clear"}))

    def _log_vonage_control_message(self, text: str) -> None:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            logger.info("Vonage text message: %s", text)
            return
        logger.info("Vonage control event: %s", payload)

    def _parse_openai_event(self, raw_event: Union[str, bytes]) -> Optional[dict[str, Any]]:
        if isinstance(raw_event, bytes):
            raw_event = raw_event.decode("utf-8")
        try:
            return json.loads(raw_event)
        except json.JSONDecodeError:
            logger.warning("Ignoring non-JSON OpenAI event: %s", raw_event)
            return None
