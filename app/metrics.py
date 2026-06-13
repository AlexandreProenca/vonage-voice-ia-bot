from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

ACTIVE_CALLS = Gauge(
    "voice_active_calls",
    "Calls currently bridged between Vonage and OpenAI Realtime",
)

CALLS_TOTAL = Counter(
    "voice_calls_total",
    "Finished or rejected calls by outcome",
    ["status"],
)

CALL_DURATION_SECONDS = Histogram(
    "voice_call_duration_seconds",
    "Duration of bridged calls",
    buckets=(5, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600),
)

OPENAI_CONNECT_SECONDS = Histogram(
    "voice_openai_connect_seconds",
    "Time to connect to OpenAI Realtime and send session.update",
    buckets=(0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10),
)

TIME_TO_FIRST_AUDIO_SECONDS = Histogram(
    "voice_time_to_first_audio_seconds",
    "Time between the caller finishing speaking and the first assistant audio delta",
    buckets=(0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 8, 13),
)

BARGE_INS_TOTAL = Counter(
    "voice_barge_ins_total",
    "Times the caller interrupted assistant audio",
)

OPENAI_ERROR_EVENTS_TOTAL = Counter(
    "voice_openai_error_events_total",
    "Error events received from OpenAI Realtime",
)

OPENAI_RECONNECTS_TOTAL = Counter(
    "voice_openai_reconnects_total",
    "Mid-call reconnections to OpenAI Realtime",
)

MCP_CALLS_TOTAL = Counter(
    "voice_mcp_calls_total",
    "MCP tool call outcomes",
    ["status"],
)

CALL_TRANSFERS_TOTAL = Counter(
    "voice_call_transfers_total",
    "Emergency transfers to a human operator by outcome",
    ["status"],
)

CALL_STORE_SAVES_TOTAL = Counter(
    "voice_call_store_saves_total",
    "Call records persisted to PostgreSQL by outcome",
    ["status"],
)
