from __future__ import annotations

import json
from contextlib import AbstractAsyncContextManager
from typing import Any, Optional, Protocol

import websockets

from app.mcp_tools import build_mcp_tools
from app.prompts import PHONE_RECEPTIONIST_PROMPT
from app.settings import Settings

TRANSFER_TOOL_NAME = "transfer_to_human"


def build_transfer_tool(settings: Settings) -> Optional[dict[str, Any]]:
    if not settings.emergency_transfer_enabled:
        return None
    return {
        "type": "function",
        "name": TRANSFER_TOOL_NAME,
        "description": (
            "Transfer this phone call to a human operator immediately. Call this "
            "as soon as the caller is, or appears to be, in an emergency or "
            "dangerous situation (accident with injuries, medical issue, threat, "
            "unsafe location), or when they explicitly ask for a human. Do not "
            "ask for permission first."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {
                    "type": "string",
                    "description": "Short reason for the transfer.",
                }
            },
            "required": ["reason"],
        },
    }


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
                # semantic_vad only triggers on audio that sounds like real
                # speech, so line echo of the bot's own voice no longer cancels
                # responses mid-sentence (turn_detected loop).
                "turn_detection": {
                    "type": "semantic_vad",
                    "eagerness": "auto",
                    "create_response": True,
                    "interrupt_response": True,
                },
            },
            "output": {
                "format": {"type": "audio/pcm", "rate": 24000},
                "voice": settings.openai_voice,
            },
        },
        "reasoning": {"effort": "low"},
    }

    tools = build_mcp_tools(settings.mcp_servers)
    transfer_tool = build_transfer_tool(settings)
    if transfer_tool:
        tools = [*tools, transfer_tool]
    if tools:
        session["tools"] = tools
        session["tool_choice"] = settings.mcp_tool_choice

    await socket.send(
        json.dumps(
            {
                "type": "session.update",
                "session": session,
            }
        )
    )
