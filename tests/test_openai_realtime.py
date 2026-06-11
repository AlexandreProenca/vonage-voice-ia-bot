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
    assert session["tools"] == [
        {
            "type": "mcp",
            "server_label": "openai_docs",
            "server_url": "https://developers.openai.com/mcp",
            "allowed_tools": ["search_openai_docs", "fetch_openai_doc"],
            "require_approval": "never",
        }
    ]
