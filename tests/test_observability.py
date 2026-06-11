from app.observability import (
    NoopVoiceTrace,
    create_voice_trace,
    safe_call_context,
)
from app.settings import Settings


def test_safe_call_context_masks_phone_numbers_by_default() -> None:
    context = {
        "correlation_id": "call-123",
        "caller": "+1 555 123 4567",
        "called": "17607090100",
    }

    assert safe_call_context(context, include_pii=False) == {
        "correlation_id": "call-123",
        "caller": "***4567",
        "called": "***0100",
    }


def test_safe_call_context_can_include_pii_when_explicitly_enabled() -> None:
    context = {
        "correlation_id": "call-123",
        "caller": "+1 555 123 4567",
        "called": "17607090100",
    }

    assert safe_call_context(context, include_pii=True)["caller"] == "+1 555 123 4567"


def test_create_voice_trace_is_noop_without_langsmith_api_key() -> None:
    trace = create_voice_trace(Settings(langsmith_tracing=True, langsmith_api_key=None))

    assert isinstance(trace, NoopVoiceTrace)
