import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.mcp_tools import McpConfigError
from app.settings import Settings


def test_health_returns_ok_and_active_call_count() -> None:
    app = create_app(Settings(openai_api_key="test"))
    client = TestClient(app)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "active_calls": 0}


def test_answer_returns_vonage_websocket_ncco_with_auth() -> None:
    settings = Settings(
        openai_api_key="test",
        public_base_url="https://voice.example.com",
        vonage_number="17607090100",
        vonage_ws_auth_token="shared-secret",
    )
    app = create_app(settings)
    client = TestClient(app)

    response = client.get("/webhooks/answer?uuid=call-123&from=15551234567&to=17607090100")

    assert response.status_code == 200
    ncco = response.json()
    connect = ncco[-1]
    endpoint = connect["endpoint"][0]
    assert connect["action"] == "connect"
    assert connect["eventUrl"] == ["https://voice.example.com/webhooks/event"]
    assert connect["eventType"] == "synchronous"
    assert endpoint["type"] == "websocket"
    assert endpoint["uri"] == "wss://voice.example.com/voice"
    assert endpoint["content-type"] == "audio/l16;rate=16000"
    assert endpoint["authorization"] == {"type": "custom", "value": "Bearer shared-secret"}
    assert endpoint["headers"]["correlation_id"] == "call-123"


def test_singular_answer_webhook_alias_matches_vonage_configuration() -> None:
    settings = Settings(
        openai_api_key="test",
        public_base_url="http://72.61.37.169:9999",
        vonage_number="17607090100",
    )
    app = create_app(settings)
    client = TestClient(app)

    response = client.get("/webhook/answer?uuid=call-123&from=5548996383097&to=17607090100")

    assert response.status_code == 200
    ncco = response.json()
    connect = ncco[-1]
    endpoint = connect["endpoint"][0]
    assert connect["eventUrl"] == ["http://72.61.37.169:9999/webhooks/event"]
    assert endpoint["uri"] == "ws://72.61.37.169:9999/voice"
    assert endpoint["headers"]["correlation_id"] == "call-123"


def test_singular_answer_webhook_accepts_post_json_from_vonage() -> None:
    settings = Settings(
        openai_api_key="test",
        public_base_url="http://72.61.37.169:9999",
        vonage_number="17607090100",
    )
    app = create_app(settings)
    client = TestClient(app)

    response = client.post(
        "/webhook/answer",
        json={
            "uuid": "post-call-123",
            "from": "5548996383097",
            "to": "17607090100",
            "conversation_uuid": "CON-test",
        },
    )

    assert response.status_code == 200
    endpoint = response.json()[-1]["endpoint"][0]
    assert endpoint["uri"] == "ws://72.61.37.169:9999/voice"
    assert endpoint["content-type"] == "audio/l16;rate=16000"
    assert endpoint["headers"]["correlation_id"] == "post-call-123"
    assert endpoint["headers"]["caller"] == "5548996383097"


def test_plural_answer_webhook_accepts_post_form_from_vonage() -> None:
    app = create_app(Settings(openai_api_key="test"))
    client = TestClient(app)

    response = client.post(
        "/webhooks/answer",
        data={"uuid": "form-call-123", "from": "5548996383097", "to": "17607090100"},
    )

    assert response.status_code == 200
    endpoint = response.json()[-1]["endpoint"][0]
    assert endpoint["headers"]["correlation_id"] == "form-call-123"
    assert endpoint["headers"]["caller"] == "5548996383097"


def test_singular_event_webhook_alias_accepts_vonage_events() -> None:
    app = create_app(Settings(openai_api_key="test"))
    client = TestClient(app)

    response = client.post("/webhook/event", json={"status": "started"})

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_event_webhook_tolerates_malformed_body() -> None:
    app = create_app(Settings(openai_api_key="test"))
    client = TestClient(app)

    response = client.post(
        "/webhooks/event",
        content=b"not-json",
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_create_app_fails_fast_on_invalid_mcp_config() -> None:
    with pytest.raises(McpConfigError):
        create_app(Settings(openai_api_key="test", mcp_servers="{not json"))


def test_metrics_endpoint_exposes_prometheus_metrics() -> None:
    app = create_app(Settings(openai_api_key="test"))
    client = TestClient(app)

    response = client.get("/metrics")

    assert response.status_code == 200
    assert "voice_active_calls" in response.text
    assert "voice_time_to_first_audio_seconds" in response.text


def test_answer_ncco_plays_greeting_before_connecting() -> None:
    settings = Settings(
        openai_api_key="test",
        public_base_url="https://voice.example.com",
        greeting_text="Hi! You've reached Bass Towing Service. How can I help you?",
    )
    client = TestClient(create_app(settings))

    ncco = client.get("/webhooks/answer?uuid=call-123&from=15551234567").json()

    assert [action["action"] for action in ncco] == ["talk", "connect"]
    talk = ncco[0]
    assert talk["text"].startswith("Hi! You've reached Bass Towing")
    assert talk["language"] == "en-US"
    assert talk["bargeIn"] is False


def test_answer_ncco_skips_greeting_when_text_is_empty() -> None:
    settings = Settings(
        openai_api_key="test",
        public_base_url="https://voice.example.com",
        greeting_text="",
    )
    client = TestClient(create_app(settings))

    ncco = client.get("/webhooks/answer?uuid=call-123&from=15551234567").json()

    assert [action["action"] for action in ncco] == ["connect"]


def test_answer_ncco_includes_record_action_when_recording_enabled() -> None:
    settings = Settings(
        openai_api_key="test",
        public_base_url="https://voice.example.com",
        recording_enabled=True,
    )
    client = TestClient(create_app(settings))

    ncco = client.get("/webhooks/answer?uuid=call-1&from=15551234567").json()

    assert ncco[0]["action"] == "record"  # first, so the whole call is captured
    assert ncco[0]["eventUrl"] == ["https://voice.example.com/webhooks/recording"]
    assert ncco[0]["split"] == "conversation"
    assert [a["action"] for a in ncco] == ["record", "talk", "connect"]


def test_answer_ncco_omits_record_action_by_default() -> None:
    settings = Settings(openai_api_key="test", public_base_url="https://voice.example.com")
    client = TestClient(create_app(settings))
    ncco = client.get("/webhooks/answer?uuid=call-1&from=15551234567").json()
    assert all(a["action"] != "record" for a in ncco)


def test_recording_webhook_persists_event(monkeypatch) -> None:
    settings = Settings(openai_api_key="test", database_url="postgresql://u:p@h/db")
    app = create_app(settings)
    client = TestClient(app)

    saved = {}

    async def fake_save(payload):
        saved.update(payload)

    app.state.call_store.save_recording = fake_save
    response = client.post(
        "/webhooks/recording",
        json={"conversation_uuid": "CON-1", "recording_url": "https://x/rec"},
    )
    assert response.status_code == 200
    assert saved["conversation_uuid"] == "CON-1"
