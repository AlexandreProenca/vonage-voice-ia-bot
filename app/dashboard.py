from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from app import report

logger = logging.getLogger(__name__)

router = APIRouter()

DASHBOARD_HTML = Path(__file__).parent / "static" / "dashboard.html"

MODEL_LIST_URLS = {
    "openai": "https://api.openai.com/v1/models",
    "xai": "https://api.x.ai/v1/models",
}

# Used when the provider key is missing or its models API is unreachable.
REALTIME_MODEL_FALLBACKS = {
    "openai": ["gpt-realtime-2", "gpt-realtime", "gpt-realtime-mini"],
    "xai": ["grok-voice-think-fast-1.0", "grok-voice-latest"],
}

REALTIME_VOICES = {
    "openai": ["alloy", "ash", "ballad", "cedar", "coral", "echo", "marin", "sage", "shimmer", "verse"],
    "xai": ["ara", "eve", "leo", "rex", "sal"],
}

_MODELS_CACHE_TTL_SECONDS = 300
_models_cache: dict[str, tuple[float, list[str]]] = {}


async def _remote_model_ids(provider: str, api_key: str) -> list[str]:
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(
            MODEL_LIST_URLS[provider], headers={"Authorization": f"Bearer {api_key}"}
        )
        response.raise_for_status()
        return [model.get("id", "") for model in response.json().get("data", [])]


def _filter_realtime_models(provider: str, model_ids: list[str]) -> list[str]:
    needle = "realtime" if provider == "openai" else "voice"
    models = sorted(model_id for model_id in model_ids if needle in model_id)
    return models or REALTIME_MODEL_FALLBACKS[provider]

# Settings fields the dashboard may change at runtime. Values apply to new
# calls only and revert to the environment values on restart.
class ConfigUpdate(BaseModel):
    llm_provider: Optional[str] = Field(None, pattern=r"^(openai|xai)$")
    openai_realtime_model: Optional[str] = Field(None, min_length=1, max_length=100)
    xai_realtime_model: Optional[str] = Field(None, min_length=1, max_length=100)
    openai_voice: Optional[str] = Field(None, min_length=1, max_length=50)
    xai_voice: Optional[str] = Field(None, min_length=1, max_length=50)
    greeting_text: Optional[str] = Field(None, min_length=1, max_length=500)
    agent_prompt: Optional[str] = Field(None, min_length=20, max_length=20000)
    account_holder: Optional[str] = Field(None, max_length=200)
    account_document: Optional[str] = Field(None, max_length=50)
    account_line: Optional[str] = Field(None, max_length=30)
    account_address: Optional[str] = Field(None, max_length=300)
    emergency_transfer_number: Optional[str] = Field(None, pattern=r"^\d{8,15}$")
    max_concurrent_calls: Optional[int] = Field(None, ge=1, le=100)
    max_call_duration_seconds: Optional[int] = Field(None, ge=60, le=14400)
    openai_reconnect_attempts: Optional[int] = Field(None, ge=0, le=10)
    mcp_tool_choice: Optional[str] = Field(None, pattern=r"^(auto|none|required)$")
    mcp_auto_approve: Optional[bool] = None
    recording_enabled: Optional[bool] = None


def _require_token(request: Request) -> None:
    settings = request.app.state.settings
    if not settings.dashboard_token:
        raise HTTPException(status_code=403, detail="dashboard disabled: DASHBOARD_TOKEN is not set")

    authorization = request.headers.get("authorization", "")
    token = ""
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        token = request.query_params.get("token", "")
    if token != settings.dashboard_token:
        raise HTTPException(status_code=401, detail="invalid dashboard token")


@router.get("/dashboard")
async def dashboard_page() -> FileResponse:
    return FileResponse(DASHBOARD_HTML, media_type="text/html")


def _build_snapshot(request: Request) -> dict[str, Any]:
    snapshot = request.app.state.call_registry.snapshot()
    snapshot["stats"]["max_concurrent_calls"] = request.app.state.settings.max_concurrent_calls
    return snapshot


@router.get("/dashboard/api/calls")
async def calls_snapshot(request: Request) -> JSONResponse:
    _require_token(request)
    return JSONResponse(_build_snapshot(request))


@router.get("/dashboard/api/stream")
async def calls_stream(request: Request) -> StreamingResponse:
    _require_token(request)
    registry = request.app.state.call_registry

    async def event_generator() -> Any:
        last_version = -1
        idle_ticks = 0
        # ~1s reaction time; snapshot() only runs when the registry changed.
        poll_interval = 1.0
        keepalive_after = 15  # seconds of no change before a comment ping
        while True:
            if await request.is_disconnected():
                break
            if registry.version != last_version:
                last_version = registry.version
                idle_ticks = 0
                yield f"data: {json.dumps(_build_snapshot(request))}\n\n"
            else:
                idle_ticks += 1
                if idle_ticks >= keepalive_after:
                    idle_ticks = 0
                    yield ": keepalive\n\n"
            await asyncio.sleep(poll_interval)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _config_payload(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    return {
        "editable": {
            "llm_provider": settings.llm_provider,
            "openai_realtime_model": settings.openai_realtime_model,
            "xai_realtime_model": settings.xai_realtime_model,
            "openai_voice": settings.openai_voice,
            "xai_voice": settings.xai_voice,
            "greeting_text": settings.greeting_text,
            "agent_prompt": settings.agent_prompt,
            "account_holder": settings.account_holder,
            "account_document": settings.account_document,
            "account_line": settings.account_line,
            "account_address": settings.account_address,
            "emergency_transfer_number": settings.emergency_transfer_number,
            "max_concurrent_calls": settings.max_concurrent_calls,
            "max_call_duration_seconds": settings.max_call_duration_seconds,
            "openai_reconnect_attempts": settings.openai_reconnect_attempts,
            "mcp_tool_choice": settings.mcp_tool_choice,
            "mcp_auto_approve": settings.mcp_auto_approve,
            "recording_enabled": settings.recording_enabled,
        },
        "readonly": {
            "vonage_number": settings.vonage_number,
            "public_base_url": settings.public_base_url,
            "active_model": settings.realtime_model(),
            "openai_key_configured": bool(settings.openai_api_key),
            "xai_key_configured": bool(settings.xai_api_key),
            "mcp_servers": settings.mcp_servers,
            "emergency_transfer_enabled": settings.emergency_transfer_enabled,
        },
    }


@router.get("/dashboard/api/config")
async def get_config(request: Request) -> JSONResponse:
    _require_token(request)
    return JSONResponse(_config_payload(request))


@router.get("/dashboard/api/models")
async def list_models(request: Request) -> JSONResponse:
    _require_token(request)
    settings = request.app.state.settings
    keys = {"openai": settings.openai_api_key, "xai": settings.xai_api_key}

    models: dict[str, list[str]] = {}
    for provider, api_key in keys.items():
        if not api_key:
            models[provider] = REALTIME_MODEL_FALLBACKS[provider]
            continue
        cached = _models_cache.get(provider)
        if cached and time.monotonic() - cached[0] < _MODELS_CACHE_TTL_SECONDS:
            models[provider] = cached[1]
            continue
        try:
            models[provider] = _filter_realtime_models(provider, await _remote_model_ids(provider, api_key))
            _models_cache[provider] = (time.monotonic(), models[provider])
        except Exception:
            logger.warning("Listing %s models failed; using fallback list", provider, exc_info=True)
            models[provider] = REALTIME_MODEL_FALLBACKS[provider]

    return JSONResponse({"models": models, "voices": REALTIME_VOICES})


@router.put("/dashboard/api/config")
async def update_config(request: Request, update: ConfigUpdate) -> JSONResponse:
    _require_token(request)
    settings = request.app.state.settings
    changes = update.model_dump(exclude_none=True)

    if changes.get("llm_provider") == "xai" and not settings.xai_api_key:
        raise HTTPException(
            status_code=422,
            detail="XAI_API_KEY is not configured; set it in the environment before switching to Grok Voice",
        )
    if changes.get("llm_provider") == "openai" and not settings.openai_api_key:
        raise HTTPException(status_code=422, detail="OPENAI_API_KEY is not configured")

    for key, value in changes.items():
        setattr(settings, key, value)
    if "llm_provider" in changes:
        # Switch the cost model together with the provider (tokens vs per-minute).
        pricing = settings.realtime_pricing()
        request.app.state.call_registry.pricing = {**pricing, "per_minute": pricing.get("per_minute")}
    if changes:
        logger.info("Dashboard config update: %s", changes)
    return JSONResponse({"updated": list(changes.keys()), **_config_payload(request)})


def _account_info(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    return {
        "holder": settings.account_holder,
        "document": settings.account_document,
        "line": settings.account_line_number(),
        "address": settings.account_address,
    }


async def _resolve_report(request: Request):
    """Shared setup for the report endpoints: auth, persistence check, period."""
    _require_token(request)
    store = request.app.state.call_store
    if not store.enabled:
        raise HTTPException(status_code=503, detail="call persistence is disabled (set DATABASE_URL)")
    try:
        start, end = report.parse_period(
            request.query_params.get("from"), request.query_params.get("to")
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"invalid period: {exc}") from exc
    data = await store.report(start, end)
    return start, end, data


@router.get("/dashboard/api/report")
async def report_json(request: Request) -> JSONResponse:
    start, end, data = await _resolve_report(request)
    return JSONResponse(
        {
            "account": _account_info(request),
            "period": {"from": start.isoformat(), "to": end.isoformat(), "label": report.period_label(start, end)},
            **data,
        }
    )


@router.get("/dashboard/reports")
async def report_html(request: Request) -> HTMLResponse:
    start, end, data = await _resolve_report(request)
    currency = request.app.state.settings.report_currency
    html = report.build_statement_html(_account_info(request), data, start, end, currency)
    return HTMLResponse(html)


@router.get("/dashboard/api/calls/{call_uuid}/transcript")
async def call_transcript(request: Request, call_uuid: str) -> JSONResponse:
    _require_token(request)
    store = request.app.state.call_store
    if not store.enabled:
        raise HTTPException(status_code=503, detail="call persistence is disabled (set DATABASE_URL)")
    data = await store.fetch_transcript(call_uuid)
    if data is None:
        raise HTTPException(status_code=404, detail="call not found")
    return JSONResponse(data)


@router.get("/dashboard/api/calls/{call_uuid}/recording")
async def call_recording_meta(request: Request, call_uuid: str) -> JSONResponse:
    _require_token(request)
    store = request.app.state.call_store
    if not store.enabled:
        raise HTTPException(status_code=503, detail="call persistence is disabled (set DATABASE_URL)")
    recording = await store.fetch_recording(call_uuid)
    return JSONResponse({"available": recording is not None, "recording": recording})


@router.get("/dashboard/api/calls/{call_uuid}/recording/audio")
async def call_recording_audio(request: Request, call_uuid: str) -> StreamingResponse:
    _require_token(request)
    settings = request.app.state.settings
    store = request.app.state.call_store
    if not store.enabled:
        raise HTTPException(status_code=503, detail="call persistence is disabled (set DATABASE_URL)")
    recording = await store.fetch_recording(call_uuid)
    if recording is None:
        raise HTTPException(status_code=404, detail="recording not found")

    from app.call_control import generate_vonage_jwt

    token = generate_vonage_jwt(settings)
    if not token:
        raise HTTPException(status_code=503, detail="Vonage credentials not configured to fetch the recording")

    media_type = "audio/wav" if settings.recording_format == "wav" else "audio/mpeg"

    async def proxy() -> Any:
        async with httpx.AsyncClient(timeout=30) as client:
            async with client.stream(
                "GET", recording["recording_url"], headers={"Authorization": f"Bearer {token}"}
            ) as upstream:
                upstream.raise_for_status()
                async for chunk in upstream.aiter_bytes():
                    yield chunk

    return StreamingResponse(
        proxy(),
        media_type=media_type,
        headers={"Content-Disposition": f'inline; filename="{call_uuid}.{settings.recording_format}"'},
    )


@router.get("/dashboard/api/report.csv")
async def report_csv(request: Request) -> PlainTextResponse:
    start, end, data = await _resolve_report(request)
    filename = f"chamadas_{start:%Y%m%d}_{end:%Y%m%d}.csv"
    return PlainTextResponse(
        report.build_statement_csv(data),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
