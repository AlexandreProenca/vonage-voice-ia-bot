import asyncio
import time

import pytest

import app.observability as observability
from app.observability import (
    LangSmithVoiceTrace,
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


@pytest.mark.asyncio
async def test_record_span_does_not_block_on_slow_uploads(monkeypatch: pytest.MonkeyPatch) -> None:
    uploads: list[str] = []

    async def slow_upload(func, *args, **kwargs):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0.05)
        uploads.append(getattr(func, "__name__", repr(func)))

    monkeypatch.setattr(observability, "_safe_to_thread", slow_upload)

    settings = Settings(langsmith_tracing=True, langsmith_api_key="test-key")
    trace = create_voice_trace(settings)
    assert isinstance(trace, LangSmithVoiceTrace)

    await trace.start()
    started = time.perf_counter()
    await trace.record_span("openai.realtime.session_update", inputs={}, outputs={})
    elapsed = time.perf_counter() - started

    # Spans only enqueue work; the (slow) upload happens in the background.
    assert elapsed < 0.04

    await trace.end(status="completed")
    # end() flushes the queue: root post + 3 span ops + root end/patch.
    assert len(uploads) == 6
