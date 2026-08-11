from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any, Optional
from urllib.parse import parse_qs
from uuid import uuid4

from fastapi import FastAPI, Request, Response, WebSocket, status
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app import metrics
from app.bridge import OpenAIConnector, VoiceBridge
from app.call_control import CallTransferService
from app.call_registry import CallRegistry
from app.call_store import CallStore
from app.dashboard import router as dashboard_router
from app.memory import ConversationMemory
from app.logging_setup import bind_call_id, configure_logging
from app.mcp_tools import build_mcp_tools
from app.observability import build_call_context, safe_call_context, trace_webhook
from app.openai_realtime import openai_websocket_connector
from app.otel import call_span, setup_tracing
from app.settings import Settings

logger = logging.getLogger(__name__)

FAILURE_STATUSES = {"timeout", "failed", "rejected", "unanswered", "busy"}


def create_app(
    settings: Optional[Settings] = None,
    openai_connector: Optional[OpenAIConnector] = None,
) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level, settings.log_format)

    # Fail fast: an invalid MCP_SERVERS value should break the deploy, not the
    # first call that reaches initialize_realtime_session.
    build_mcp_tools(settings.mcp_servers)

    if not settings.vonage_ws_auth_token:
        logger.warning(
            "VONAGE_WS_AUTH_TOKEN is not set; /voice accepts unauthenticated "
            "connections and each one opens a paid OpenAI Realtime session"
        )

    transfer_service = CallTransferService(settings)
    if not transfer_service.enabled:
        logger.warning(
            "Emergency call transfer is disabled; set VONAGE_APPLICATION_ID, "
            "VONAGE_PRIVATE_KEY and EMERGENCY_TRANSFER_NUMBER to enable it"
        )
    else:
        transfer_service.validate()

    app = FastAPI(title="Vonage Voice Bot", version="0.1.0")
    app.state.settings = settings
    app.state.openai_connector = openai_connector or openai_websocket_connector
    app.state.active_calls = 0
    call_store = CallStore(settings)
    app.state.call_store = call_store
    if not call_store.enabled:
        logger.warning("DATABASE_URL is not set; call persistence is disabled")
    app.state.call_registry = CallRegistry(
        on_completed=call_store.enqueue, pricing=settings.realtime_pricing()
    )
    memory = ConversationMemory(settings)
    app.state.memory = memory
    if not memory.enabled:
        logger.warning("REDIS_URL is not set; conversation memory is disabled")
    app.include_router(dashboard_router)

    @app.on_event("startup")
    async def start_call_store() -> None:
        await call_store.start()

    @app.on_event("shutdown")
    async def close_background_services() -> None:
        await call_store.close()
        await memory.close()
    if not settings.dashboard_token:
        logger.warning("DASHBOARD_TOKEN is not set; /dashboard API is disabled")
    setup_tracing(app, settings)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "active_calls": app.state.active_calls}

    @app.get("/metrics")
    async def metrics_endpoint() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/webhooks/answer")
    @app.get("/webhook/answer")
    @app.post("/webhooks/answer")
    @app.post("/webhook/answer")
    async def answer(request: Request) -> JSONResponse:
        params = await _vonage_request_params(request)
        call_uuid = _param(params, "uuid") or str(uuid4())
        bind_call_id(call_uuid)
        caller = _param(params, "from", "")
        called = _param(params, "to", settings.vonage_number)
        app.state.call_registry.handle_answer(call_uuid, caller, called)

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

        ncco: list[dict[str, object]] = []
        if settings.recording_enabled:
            # First action so the whole call (greeting included) is recorded;
            # it runs asynchronously while the NCCO proceeds to connect.
            ncco.append(
                {
                    "action": "record",
                    "eventUrl": [settings.public_http_url("/webhooks/recording")],
                    "eventMethod": "POST",
                    "split": "conversation",
                    "channels": settings.recording_channels,
                    "format": settings.recording_format,
                    "beepStart": settings.recording_beep,
                }
            )
        if settings.greeting_text:
            ncco.append(
                {
                    "action": "talk",
                    "text": settings.greeting_text,
                    "language": settings.greeting_language,
                    "bargeIn": False,
                }
            )
        ncco.append(
            {
                "action": "connect",
                "eventType": "synchronous",
                "eventUrl": [settings.public_http_url("/webhooks/event")],
                "from": settings.vonage_number,
                "endpoint": [endpoint],
            }
        )
        await trace_webhook(
            settings,
            name="vonage.answer_webhook",
            inputs={
                "call": safe_call_context(
                    {"correlation_id": call_uuid, "caller": caller, "called": called},
                    include_pii=settings.langsmith_include_pii,
                )
            },
            outputs={
                "websocket_uri": endpoint["uri"],
                "content_type": endpoint["content-type"],
                "authorization_present": "authorization" in endpoint,
            },
            metadata={"route": str(request.url.path)},
        )
        return JSONResponse(ncco)

    @app.post("/webhooks/event")
    @app.post("/webhook/event")
    async def event(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            logger.warning("Vonage event webhook with malformed body; ignoring")
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        logger.info("Vonage call event: %s", payload)
        app.state.call_registry.handle_vonage_event(payload)

        if payload.get("status") in FAILURE_STATUSES:
            await trace_webhook(
                settings,
                name="vonage.event_webhook",
                inputs={"status": payload.get("status"), "uuid": payload.get("uuid")},
                outputs={"fallback_talk": True},
                metadata={"route": str(request.url.path)},
            )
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

        await trace_webhook(
            settings,
            name="vonage.event_webhook",
            inputs={"status": payload.get("status"), "uuid": payload.get("uuid")},
            outputs={"ok": True},
            metadata={"route": str(request.url.path)},
        )
        return JSONResponse({"ok": True})

    @app.post("/webhooks/recording")
    @app.post("/webhook/recording")
    async def recording(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        logger.info(
            "Vonage recording event: conversation=%s url_present=%s",
            payload.get("conversation_uuid"),
            bool(payload.get("recording_url")),
        )
        await app.state.call_store.save_recording(payload)
        return JSONResponse({"ok": True})

    @app.websocket("/voice")
    async def voice(websocket: WebSocket) -> None:
        await websocket.accept()

        if not _is_authorized(websocket, settings):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        if not settings.realtime_api_key():
            logger.error("No API key configured for LLM provider %s", settings.llm_provider)
            await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
            return

        if app.state.active_calls >= settings.max_concurrent_calls:
            logger.warning(
                "Rejecting call: %d active calls (limit %d)",
                app.state.active_calls,
                settings.max_concurrent_calls,
            )
            metrics.CALLS_TOTAL.labels(status="rejected_capacity").inc()
            await websocket.close(code=status.WS_1013_TRY_AGAIN_LATER)
            return

        call_context = build_call_context(websocket, settings)
        call_id = call_context.get("correlation_id") or str(uuid4())
        bind_call_id(call_id)

        bridge = VoiceBridge(
            settings,
            app.state.openai_connector,
            call_context=call_context,
            transfer_service=transfer_service,
            call_registry=app.state.call_registry,
            memory=memory,
        )
        app.state.active_calls += 1
        metrics.ACTIVE_CALLS.inc()
        call_started = time.monotonic()
        outcome = "completed"
        try:
            with call_span(call_id):
                await asyncio.wait_for(
                    bridge.run(websocket),
                    timeout=settings.max_call_duration_seconds,
                )
            # The bridge may finish with the caller still connected (agent
            # ended the call); closing the leg makes Vonage hang up.
            try:
                await websocket.close(code=status.WS_1000_NORMAL_CLOSURE)
            except Exception:
                pass  # caller already disconnected
        except asyncio.TimeoutError:
            outcome = "timeout"
            logger.warning(
                "Call exceeded max duration of %ds; closing",
                settings.max_call_duration_seconds,
            )
            await websocket.close(code=status.WS_1000_NORMAL_CLOSURE)
        except Exception:
            outcome = "error"
            logger.exception("Voice bridge failed")
            await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
        finally:
            app.state.active_calls -= 1
            metrics.ACTIVE_CALLS.dec()
            metrics.CALLS_TOTAL.labels(status=outcome).inc()
            metrics.CALL_DURATION_SECONDS.observe(time.monotonic() - call_started)

    return app


async def _vonage_request_params(request: Request) -> dict[str, Any]:
    params: dict[str, Any] = dict(request.query_params)
    if request.method != "POST":
        return params

    content_type = request.headers.get("content-type", "")
    try:
        if "application/json" in content_type:
            payload = await request.json()
            if isinstance(payload, dict):
                params.update(payload)
        elif "application/x-www-form-urlencoded" in content_type:
            body = (await request.body()).decode("utf-8")
            params.update({key: values[-1] for key, values in parse_qs(body).items() if values})
    except Exception:
        logger.exception("Failed to parse Vonage answer webhook body")
    return params


def _param(params: dict[str, Any], key: str, default: str = "") -> str:
    value = params.get(key, default)
    if value is None:
        return default
    return str(value)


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


app = create_app()
