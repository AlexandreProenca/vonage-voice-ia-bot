from __future__ import annotations

import json
from contextlib import AbstractAsyncContextManager
from typing import Any, Optional, Protocol

import websockets

from app.mcp_tools import build_mcp_tools
from app.settings import Settings

TRANSFER_TOOL_NAME = "transfer_to_human"
END_CALL_TOOL_NAME = "end_call"

END_CALL_TOOL = {
    "type": "function",
    "name": END_CALL_TOOL_NAME,
    "description": (
        "Hang up this phone call. Use it after saying a short goodbye, when "
        "the conversation is finished: dispatch confirmed, caller cancelled, "
        "request is out of scope, or the caller is abusive/spamming."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "Short reason for ending the call."}
        },
        "required": ["reason"],
    },
}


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
    api_key = settings.realtime_api_key()
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY (or XAI_API_KEY when LLM_PROVIDER=xai) is required to open /voice sessions"
        )

    headers = {"Authorization": f"Bearer {api_key}"}
    if settings.llm_provider != "xai":
        headers["OpenAI-Safety-Identifier"] = settings.openai_safety_identifier
    # compression=None disables permessage-deflate: compressing base64 PCM in a
    # realtime path costs CPU and latency on every audio message for no gain.
    return websockets.connect(
        settings.realtime_url(),
        additional_headers=headers,
        max_size=None,
        compression=None,
    )


async def initialize_realtime_session(
    socket: RealtimeSocket, settings: Settings, extra_instructions: str = ""
) -> None:
    if settings.llm_provider == "xai":
        # Grok Voice only supports server VAD; a higher threshold compensates
        # for the missing semantic filtering against line echo.
        turn_detection: dict[str, Any] = {
            "type": "server_vad",
            "threshold": 0.6,
            "create_response": True,
            "interrupt_response": True,
            "silence_duration_ms": 500,
            "prefix_padding_ms": 300,
        }
        # xAI's built-in transcription takes optional language hints, not a model.
        transcription: dict[str, Any] = {}
    else:
        # semantic_vad only triggers on audio that sounds like real speech, so
        # line echo of the bot's own voice no longer cancels responses
        # mid-sentence (turn_detected loop).
        turn_detection = {
            "type": "semantic_vad",
            "eagerness": "auto",
            "create_response": True,
            "interrupt_response": True,
        }
        transcription = {"model": settings.openai_transcription_model}

    session = {
        "type": "realtime",
        "instructions": settings.agent_prompt + (extra_instructions or ""),
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "format": {"type": "audio/pcm", "rate": 24000},
                # Caller-side transcripts feed the long-term conversation memory.
                "transcription": transcription,
                "turn_detection": turn_detection,
            },
            "output": {
                "format": {"type": "audio/pcm", "rate": 24000},
                "voice": settings.realtime_voice(),
            },
        },
    }
    if settings.llm_provider != "xai":
        session["reasoning"] = {"effort": "low"}

    tools = build_mcp_tools(settings.mcp_servers)
    transfer_tool = build_transfer_tool(settings)
    if transfer_tool:
        tools = [*tools, transfer_tool]
    tools = [*tools, END_CALL_TOOL]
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
