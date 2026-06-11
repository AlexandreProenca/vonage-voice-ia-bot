import json
import logging

from app.logging_setup import CallContextFilter, JsonFormatter, bind_call_id


def _make_record(message: str) -> logging.LogRecord:
    return logging.LogRecord(
        name="app.bridge",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )


def test_call_context_filter_injects_bound_call_id() -> None:
    bind_call_id("call-abc-123")
    record = _make_record("OpenAI event")

    assert CallContextFilter().filter(record) is True
    assert record.call_id == "call-abc-123"


def test_call_context_filter_defaults_to_dash_without_call() -> None:
    bind_call_id(None)
    record = _make_record("startup message")

    CallContextFilter().filter(record)

    assert record.call_id == "-"


def test_json_formatter_emits_structured_line_with_call_id() -> None:
    bind_call_id("call-abc-123")
    record = _make_record("Vonage control event")
    CallContextFilter().filter(record)

    payload = json.loads(JsonFormatter().format(record))

    assert payload["message"] == "Vonage control event"
    assert payload["call_id"] == "call-abc-123"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.bridge"
    assert "ts" in payload
