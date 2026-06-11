from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import FastAPI

from app.settings import Settings

logger = logging.getLogger(__name__)

_tracer: Any = None


def setup_tracing(app: FastAPI, settings: Settings) -> None:
    """Configure OpenTelemetry tracing with the OTLP/HTTP exporter.

    No-op unless OTEL_ENABLED=true. The collector endpoint comes from the
    standard OTEL_EXPORTER_OTLP_ENDPOINT environment variable (e.g. Tempo at
    http://tempo:4318).
    """
    global _tracer
    if not settings.otel_enabled:
        return
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        logger.warning("OTEL_ENABLED is set but the OpenTelemetry packages are not installed")
        return

    provider = TracerProvider(resource=Resource.create({"service.name": "vonage-voice-bot"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,metrics")
    _tracer = trace.get_tracer("vonage-voice-bot")
    logger.info("OpenTelemetry tracing enabled")


@contextmanager
def call_span(call_id: str) -> Iterator[None]:
    """Span covering a whole bridged call; no-op when tracing is disabled."""
    if _tracer is None:
        yield
        return
    with _tracer.start_as_current_span("voice.call", attributes={"voice.call_id": call_id}):
        yield
