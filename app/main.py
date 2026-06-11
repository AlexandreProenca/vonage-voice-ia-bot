from __future__ import annotations

import logging
import secrets
from typing import Optional
from uuid import uuid4

from fastapi import FastAPI, Request, WebSocket, status
from fastapi.responses import JSONResponse

from app.bridge import OpenAIConnector, VoiceBridge
from app.openai_realtime import openai_websocket_connector
from app.settings import Settings

logger = logging.getLogger(__name__)

FAILURE_STATUSES = {"timeout", "failed", "rejected", "unanswered", "busy"}


def create_app(
    settings: Optional[Settings] = None,
    openai_connector: Optional[OpenAIConnector] = None,
) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level)

    app = FastAPI(title="Vonage Voice Bot", version="0.1.0")
    app.state.settings = settings
    app.state.openai_connector = openai_connector or openai_websocket_connector

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/webhooks/answer")
    @app.get("/webhook/answer")
    async def answer(request: Request) -> JSONResponse:
        call_uuid = request.query_params.get("uuid") or str(uuid4())
        caller = request.query_params.get("from", "")
        called = request.query_params.get("to", settings.vonage_number)

        endpoint: dict[str, object] = {
            "type": "websocket",
            "uri": settings.public_ws_url("/voice"),
            "content-type": "audio/l16;rate=16000",
            "headers": {
                "correlation_id": call_uuid,
                "caller": caller,
                "called": called,
            },
        }
        if settings.vonage_ws_auth_token:
            endpoint["authorization"] = {
                "type": "custom",
                "value": f"Bearer {settings.vonage_ws_auth_token}",
            }

        ncco = [
            {
                "action": "connect",
                "eventType": "synchronous",
                "eventUrl": [settings.public_http_url("/webhooks/event")],
                "from": settings.vonage_number,
                "endpoint": [endpoint],
            }
        ]
        return JSONResponse(ncco)

    @app.post("/webhooks/event")
    @app.post("/webhook/event")
    async def event(request: Request) -> JSONResponse:
        payload = await request.json()
        logger.info("Vonage call event: %s", payload)

        if payload.get("status") in FAILURE_STATUSES:
            return JSONResponse(
                [
                    {
                        "action": "talk",
                        "text": (
                            "Sorry, the AI receptionist is unavailable right now. "
                            "Please try again later."
                        ),
                        "language": "en-US",
                    }
                ]
            )

        return JSONResponse({"ok": True})

    @app.websocket("/voice")
    async def voice(websocket: WebSocket) -> None:
        await websocket.accept()

        if not _is_authorized(websocket, settings):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        if not settings.openai_api_key:
            logger.error("OPENAI_API_KEY is not configured")
            await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
            return

        bridge = VoiceBridge(settings, app.state.openai_connector)
        try:
            await bridge.run(websocket)
        except Exception:
            logger.exception("Voice bridge failed")
            await websocket.close(code=status.WS_1011_INTERNAL_ERROR)

    return app


def _is_authorized(websocket: WebSocket, settings: Settings) -> bool:
    expected = settings.vonage_ws_auth_token
    if not expected:
        return True

    authorization = websocket.headers.get("authorization", "")
    query_token = websocket.query_params.get("token", "")
    return secrets.compare_digest(authorization, f"Bearer {expected}") or secrets.compare_digest(
        query_token,
        expected,
    )


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


app = create_app()
