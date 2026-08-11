import json

import pytest
from fastapi.testclient import TestClient

from app.call_registry import CallRegistry
from app.main import create_app
from app.settings import Settings


def make_client(**settings_overrides) -> TestClient:
    settings = Settings(openai_api_key="test", dashboard_token="secret", **settings_overrides)
    app = create_app(settings=settings)
    return TestClient(app)


def auth() -> dict[str, str]:
    return {"Authorization": "Bearer secret"}


# --- registry ---

def test_registry_tracks_call_lifecycle() -> None:
    registry = CallRegistry()
    registry.handle_vonage_event(
        {"uuid": "u1", "from": "17815010100", "to": "17607090100", "status": "started", "conversation_uuid": "c1"}
    )
    registry.handle_vonage_event({"uuid": "u1", "from": "17815010100", "to": "17607090100", "status": "answered"})

    assert registry.snapshot()["stats"]["active_count"] == 1
    record = registry.active["u1"]
    assert record.caller == "17815010100"
    assert record.status == "answered"
    assert record.answered_at is not None

    registry.handle_vonage_event(
        {"uuid": "u1", "status": "completed", "duration": "32", "disconnected_by": "user", "price": "0.002"}
    )
    snapshot = registry.snapshot()
    assert snapshot["stats"]["active_count"] == 0
    assert snapshot["stats"]["completed_today"] == 1
    assert snapshot["recent"][0]["duration_seconds"] == 32
    assert snapshot["recent"][0]["disconnected_by"] == "user"


def test_registry_ignores_websocket_leg_and_unknown_completion() -> None:
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "ws1", "to": "ws://1.2.3.4:9999/voice", "status": "started"})
    registry.handle_vonage_event({"uuid": "ghost", "status": "completed"})
    assert registry.active == {}
    assert not registry.history


def test_registry_marks_transfer_on_active_and_history() -> None:
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})
    registry.mark_transferred("u1", "accident")
    assert registry.active["u1"].transferred

    registry.handle_vonage_event({"uuid": "u1", "status": "completed", "duration": "10"})
    registry.mark_transferred("u1", "late update")
    assert registry.history[0].transferred
    assert registry.snapshot()["stats"]["transferred_today"] == 1


# --- dashboard API ---

def test_dashboard_page_is_served_without_token() -> None:
    client = make_client()
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "Monitor de Liga" in response.text


def test_calls_endpoint_requires_token() -> None:
    client = make_client()
    assert client.get("/dashboard/api/calls").status_code == 401
    assert client.get("/dashboard/api/calls", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/dashboard/api/calls", headers=auth()).status_code == 200


def test_calls_endpoint_disabled_without_configured_token() -> None:
    settings = Settings(openai_api_key="test", dashboard_token=None)
    client = TestClient(create_app(settings=settings))
    assert client.get("/dashboard/api/calls", headers=auth()).status_code == 403


def test_calls_snapshot_includes_webhook_data() -> None:
    client = make_client()
    client.post(
        "/webhooks/event",
        json={"uuid": "u1", "from": "17815010100", "to": "17607090100", "status": "answered"},
    )
    snapshot = client.get("/dashboard/api/calls", headers=auth()).json()
    assert snapshot["stats"]["active_count"] == 1
    assert snapshot["active"][0]["caller"] == "17815010100"
    assert snapshot["active"][0]["called"] == "17607090100"


def test_config_get_and_update() -> None:
    client = make_client()
    config = client.get("/dashboard/api/config", headers=auth()).json()
    assert config["editable"]["openai_voice"] == "marin"

    response = client.put(
        "/dashboard/api/config",
        headers=auth(),
        json={"openai_voice": "cedar", "max_concurrent_calls": 5},
    )
    assert response.status_code == 200
    body = response.json()
    assert sorted(body["updated"]) == ["max_concurrent_calls", "openai_voice"]
    assert body["editable"]["openai_voice"] == "cedar"
    assert body["editable"]["max_concurrent_calls"] == 5


def test_config_update_rejects_invalid_values() -> None:
    client = make_client()
    assert (
        client.put("/dashboard/api/config", headers=auth(), json={"max_concurrent_calls": 0}).status_code
        == 422
    )
    assert (
        client.put(
            "/dashboard/api/config", headers=auth(), json={"emergency_transfer_number": "+1 857"}
        ).status_code
        == 422
    )


def test_registry_counts_tool_calls_globally_and_per_call() -> None:
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})

    registry.record_tool_call("geocode_address", call_uuid="u1", item_id="i1")
    registry.record_tool_call("geocode_address", call_uuid="u1", item_id="i2")
    registry.record_tool_call("geocode_address", call_uuid="u1", item_id="i2")  # duplicate event
    registry.record_tool_call("send_whatsapp", status="failed", call_uuid="u1", item_id="i3")
    registry.record_tool_call("", call_uuid="u1")  # ignored

    snapshot = registry.snapshot()
    tools = {tool["name"]: tool for tool in snapshot["tools"]}
    assert tools["geocode_address"]["count"] == 2
    assert tools["geocode_address"]["failed"] == 0
    assert tools["send_whatsapp"]["count"] == 1
    assert tools["send_whatsapp"]["failed"] == 1
    assert snapshot["tools"][0]["name"] == "geocode_address"  # sorted by count

    assert snapshot["active"][0]["tools"] == {"geocode_address": 2, "send_whatsapp": 1}


def test_registry_keeps_tool_counts_after_call_completes() -> None:
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})
    registry.record_tool_call("driving_route_distance", call_uuid="u1")
    registry.handle_vonage_event({"uuid": "u1", "status": "completed", "duration": "10"})

    snapshot = registry.snapshot()
    assert snapshot["recent"][0]["tools"] == {"driving_route_distance": 1}
    assert snapshot["tools"][0]["count"] == 1


def test_config_switch_provider_requires_xai_key() -> None:
    client = make_client()  # no xai_api_key
    response = client.put("/dashboard/api/config", headers=auth(), json={"llm_provider": "xai"})
    assert response.status_code == 422
    assert "XAI_API_KEY" in response.text


def test_config_switch_provider_updates_pricing_mode() -> None:
    client = make_client(xai_api_key="xai-test")
    response = client.put("/dashboard/api/config", headers=auth(), json={"llm_provider": "xai"})
    assert response.status_code == 200
    assert response.json()["editable"]["llm_provider"] == "xai"
    assert response.json()["readonly"]["active_model"] == "grok-voice-think-fast-1.0"
    registry = client.app.state.call_registry
    assert registry.pricing["per_minute"] == 0.05

    response = client.put("/dashboard/api/config", headers=auth(), json={"llm_provider": "openai"})
    assert response.status_code == 200
    assert registry.pricing["per_minute"] is None


def test_models_endpoint_lists_realtime_models_per_provider(monkeypatch) -> None:
    import app.dashboard as dashboard_module

    dashboard_module._models_cache.clear()

    async def fake_remote(provider: str, api_key: str) -> list[str]:
        assert api_key in ("test", "xai-test")
        if provider == "openai":
            return ["gpt-4o", "gpt-realtime-2", "gpt-realtime-mini", "whisper-1"]
        return ["grok-4-fast", "grok-voice-think-fast-1.0", "grok-voice-latest"]

    monkeypatch.setattr(dashboard_module, "_remote_model_ids", fake_remote)
    client = make_client(xai_api_key="xai-test")

    body = client.get("/dashboard/api/models", headers=auth()).json()

    assert body["models"]["openai"] == ["gpt-realtime-2", "gpt-realtime-mini"]
    assert body["models"]["xai"] == ["grok-voice-latest", "grok-voice-think-fast-1.0"]
    assert "marin" in body["voices"]["openai"]
    assert "ara" in body["voices"]["xai"]


def test_models_endpoint_falls_back_without_key_or_on_error(monkeypatch) -> None:
    import app.dashboard as dashboard_module

    dashboard_module._models_cache.clear()

    async def broken_remote(provider: str, api_key: str) -> list[str]:
        raise ConnectionError("api down")

    monkeypatch.setattr(dashboard_module, "_remote_model_ids", broken_remote)
    client = make_client()  # openai key present (but API "down"), xai key absent

    body = client.get("/dashboard/api/models", headers=auth()).json()

    assert body["models"]["openai"] == dashboard_module.REALTIME_MODEL_FALLBACKS["openai"]
    assert body["models"]["xai"] == dashboard_module.REALTIME_MODEL_FALLBACKS["xai"]


def test_models_endpoint_requires_token() -> None:
    client = make_client()
    assert client.get("/dashboard/api/models").status_code == 401


def test_config_exposes_and_updates_agent_prompt() -> None:
    client = make_client()
    config = client.get("/dashboard/api/config", headers=auth()).json()
    assert "Bass Towing" in config["editable"]["agent_prompt"]

    new_prompt = "You are a pizza shop attendant. Take orders politely and confirm the address."
    response = client.put("/dashboard/api/config", headers=auth(), json={"agent_prompt": new_prompt})
    assert response.status_code == 200
    assert response.json()["editable"]["agent_prompt"] == new_prompt
    assert client.app.state.settings.agent_prompt == new_prompt

    # too short to be a real prompt
    assert client.put("/dashboard/api/config", headers=auth(), json={"agent_prompt": "hi"}).status_code == 422


def test_registry_version_bumps_on_mutation() -> None:
    registry = CallRegistry()
    v0 = registry.version
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})
    assert registry.version > v0
    v1 = registry.version
    registry.record_usage("u1", {"total_tokens": 10})
    assert registry.version > v1
    # no-op events (ws leg) must not bump the version
    v2 = registry.version
    registry.handle_vonage_event({"uuid": "ws1", "to": "ws://x/voice", "status": "started"})
    assert registry.version == v2


def test_registry_index_is_o1_and_survives_history_eviction() -> None:
    registry = CallRegistry(history_limit=2)
    for i in range(3):
        uid = f"u{i}"
        registry.handle_vonage_event({"uuid": uid, "from": "a", "to": "b", "status": "answered"})
        registry.handle_vonage_event({"uuid": uid, "status": "completed", "duration": "5"})

    assert registry._find_record("u0") is None  # evicted from history (maxlen=2)
    assert registry._find_record("u2") is not None
    assert len(registry._index) == 2


def test_stream_requires_token() -> None:
    client = make_client()
    assert client.get("/dashboard/api/stream").status_code == 401


@pytest.mark.asyncio
async def test_stream_emits_event_stream_and_first_snapshot() -> None:
    # Drive the generator directly (TestClient + infinite SSE generator hangs):
    # assert the first frame carries a fresh snapshot. Uses the pytest-asyncio
    # loop — asyncio.run() here would corrupt later TestClient-based tests.
    import asyncio

    from starlette.requests import Request

    from app.dashboard import calls_stream

    settings = Settings(openai_api_key="test", dashboard_token="secret")
    app = create_app(settings=settings)
    app.state.call_registry.handle_vonage_event(
        {"uuid": "u1", "from": "17815010100", "to": "17607090100", "status": "answered"}
    )

    async def _receive() -> dict:
        await asyncio.sleep(3600)  # never delivers a disconnect during the test
        return {"type": "http.request"}

    scope = {
        "type": "http",
        "method": "GET",
        "headers": [],
        "query_string": b"token=secret",
        "app": app,
    }
    request = Request(scope, receive=_receive)
    response = await calls_stream(request)
    agen = response.body_iterator
    try:
        frame = await agen.__anext__()
    finally:
        await agen.aclose()

    assert frame.startswith("data: ")
    data = json.loads(frame[len("data: ") :])
    assert data["stats"]["active_count"] == 1
    assert data["active"][0]["caller"] == "17815010100"


# --- call-bill reports ---

def _canned_report():
    return {
        "summary": {
            "calls": 2, "seconds": 90, "tokens": 4000,
            "ai_cost_usd": 0.04, "transcription_cost_usd": 0.001, "carrier_cost_usd": 0.003, "transfers": 1,
        },
        "calls": [
            {
                "call_uuid": "u1", "caller": "17815010100", "called": "17607090100",
                "started_at": "2026-06-12T13:00:00+00:00", "duration_seconds": 45,
                "disconnected_by": "user", "transferred": True, "total_tokens": 2500,
                "ai_cost_usd": 0.03, "carrier_cost_usd": 0.002,
            },
        ],
    }


def _client_with_persistence(**overrides):
    client = make_client(database_url="postgresql://u:p@h:5432/db", **overrides)

    async def fake_report(start, end):
        return _canned_report()

    client.app.state.call_store.report = fake_report  # avoid real asyncpg
    return client


def test_report_requires_token() -> None:
    client = _client_with_persistence()
    assert client.get("/dashboard/api/report").status_code == 401


def test_report_503_when_persistence_disabled() -> None:
    client = make_client()  # no DATABASE_URL
    assert client.get("/dashboard/api/report", headers=auth()).status_code == 503


def test_report_json_returns_account_period_and_data() -> None:
    client = _client_with_persistence(account_holder="Bass Towing", vonage_number="17607090100")
    response = client.get("/dashboard/api/report?from=2026-06-01&to=2026-06-30", headers=auth())
    assert response.status_code == 200
    body = response.json()
    assert body["account"]["holder"] == "Bass Towing"
    assert body["account"]["line"] == "17607090100"  # falls back to vonage_number
    assert body["period"]["label"] == "01/06/2026 a 30/06/2026"
    assert body["summary"]["calls"] == 2
    assert body["calls"][0]["caller"] == "17815010100"


def test_report_json_rejects_bad_period() -> None:
    client = _client_with_persistence()
    assert client.get("/dashboard/api/report?from=xx&to=2026-06-30", headers=auth()).status_code == 422


def test_report_html_is_printable_statement() -> None:
    client = _client_with_persistence(account_holder="Bass Towing")
    response = client.get("/dashboard/reports?token=secret")  # browser-style query token
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Conta de Chamadas" in response.text
    assert "Bass Towing" in response.text


def test_report_csv_downloads_as_attachment() -> None:
    client = _client_with_persistence()
    response = client.get("/dashboard/api/report.csv", headers=auth())
    assert response.status_code == 200
    assert "text/csv" in response.headers["content-type"]
    assert "attachment" in response.headers["content-disposition"]
    assert "data_hora" in response.text
    assert "17815010100" in response.text


def test_config_exposes_account_fields_and_updates_them() -> None:
    client = make_client()
    config = client.get("/dashboard/api/config", headers=auth()).json()
    assert "account_holder" in config["editable"]

    response = client.put(
        "/dashboard/api/config", headers=auth(), json={"account_holder": "ACME Towing"}
    )
    assert response.status_code == 200
    assert response.json()["editable"]["account_holder"] == "ACME Towing"
    assert client.app.state.settings.account_holder == "ACME Towing"


def test_transcript_endpoint_returns_saved_conversation() -> None:
    client = make_client(database_url="postgresql://u:p@h:5432/db")

    async def fake_fetch(call_uuid):
        assert call_uuid == "u1"
        return {"call_uuid": "u1", "caller": "17815010100", "called": "17607090100",
                "started_at": "2026-06-13T10:00:00+00:00",
                "transcript": [{"role": "user", "text": "preciso de reboque"}]}

    client.app.state.call_store.fetch_transcript = fake_fetch
    response = client.get("/dashboard/api/calls/u1/transcript", headers=auth())
    assert response.status_code == 200
    body = response.json()
    assert body["caller"] == "17815010100"
    assert body["transcript"][0]["text"] == "preciso de reboque"


def test_transcript_endpoint_404_when_missing() -> None:
    client = make_client(database_url="postgresql://u:p@h:5432/db")

    async def fake_fetch(call_uuid):
        return None

    client.app.state.call_store.fetch_transcript = fake_fetch
    assert client.get("/dashboard/api/calls/nope/transcript", headers=auth()).status_code == 404


def test_transcript_endpoint_requires_token_and_persistence() -> None:
    assert make_client(database_url="postgresql://u:p@h:5432/db").get(
        "/dashboard/api/calls/u1/transcript"
    ).status_code == 401
    assert make_client().get(
        "/dashboard/api/calls/u1/transcript", headers=auth()
    ).status_code == 503


def test_recording_meta_endpoint_reports_availability() -> None:
    client = make_client(database_url="postgresql://u:p@h:5432/db")

    async def fake_fetch(call_uuid):
        return {"recording_url": "https://api.nexmo.com/v1/files/r", "recording_uuid": "r",
                "size": 1024, "start_time": None, "end_time": None}

    client.app.state.call_store.fetch_recording = fake_fetch
    body = client.get("/dashboard/api/calls/u1/recording", headers=auth()).json()
    assert body["available"] is True
    assert body["recording"]["recording_uuid"] == "r"


def test_recording_meta_endpoint_when_absent() -> None:
    client = make_client(database_url="postgresql://u:p@h:5432/db")

    async def fake_fetch(call_uuid):
        return None

    client.app.state.call_store.fetch_recording = fake_fetch
    body = client.get("/dashboard/api/calls/u1/recording", headers=auth()).json()
    assert body["available"] is False


def test_recording_audio_503_without_vonage_credentials() -> None:
    client = make_client(database_url="postgresql://u:p@h:5432/db")  # no VONAGE creds

    async def fake_fetch(call_uuid):
        return {"recording_url": "https://api.nexmo.com/v1/files/r", "recording_uuid": "r",
                "size": 1, "start_time": None, "end_time": None}

    client.app.state.call_store.fetch_recording = fake_fetch
    assert client.get("/dashboard/api/calls/u1/recording/audio", headers=auth()).status_code == 503


def test_recording_endpoints_require_token() -> None:
    client = make_client(database_url="postgresql://u:p@h:5432/db")
    assert client.get("/dashboard/api/calls/u1/recording").status_code == 401
    assert client.get("/dashboard/api/calls/u1/recording/audio").status_code == 401


def test_config_exposes_recording_toggle() -> None:
    client = make_client()
    config = client.get("/dashboard/api/config", headers=auth()).json()
    assert config["editable"]["recording_enabled"] is False
    response = client.put("/dashboard/api/config", headers=auth(), json={"recording_enabled": True})
    assert response.status_code == 200
    assert client.app.state.settings.recording_enabled is True
