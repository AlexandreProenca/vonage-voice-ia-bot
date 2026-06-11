from __future__ import annotations

import json
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol

import websockets

from app.mcp_tools import build_mcp_tools
from app.prompts import PHONE_RECEPTIONIST_PROMPT
from app.settings import Settings


class RealtimeSocket(Protocol):
    async def send(self, message: str) -> None:
        ...

    def __aiter__(self) -> Any:
        ...


def openai_websocket_connector(settings: Settings) -> AbstractAsyncContextManager[RealtimeSocket]:
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required to open /voice sessions")

    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "OpenAI-Safety-Identifier": settings.openai_safety_identifier,
    }
    # compression=None disables permessage-deflate: compressing base64 PCM in a
    # realtime path costs CPU and latency on every audio message for no gain.
    return websockets.connect(
        settings.openai_realtime_url(),
        additional_headers=headers,
        max_size=None,
        compression=None,
    )


async def initialize_realtime_session(socket: RealtimeSocket, settings: Settings) -> None:
    session = {
        "type": "realtime",
        "instructions": PHONE_RECEPTIONIST_PROMPT,
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "format": {"type": "audio/pcm", "rate": 24000},
                "turn_detection": {
                    "type": "server_vad",
                    "create_response": True,
                    "interrupt_response": True,
                    "silence_duration_ms": 500,
                    "prefix_padding_ms": 300,
                    "idle_timeout_ms": 10000,
                },
            },
            "output": {
                "format": {"type": "audio/pcm", "rate": 24000},
                "voice": settings.openai_voice,
            },
        },
        "reasoning": {"effort": "low"},
    }

    mcp_tools = build_mcp_tools(settings.mcp_servers)
    if mcp_tools:
        session["tools"] = mcp_tools
        session["tool_choice"] = settings.mcp_tool_choice

    await socket.send(
        json.dumps(
            {
                "type": "session.update",
                "session": session,
            }
        )
    )
