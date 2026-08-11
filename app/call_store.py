from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any, Optional

from app import metrics
from app.call_registry import CallRecord
from app.settings import Settings

logger = logging.getLogger(__name__)

MAX_SAVE_ATTEMPTS = 3

# A numeric Vonage price string; guards against summing non-numeric junk.
_PRICE_NUMERIC = r"^[0-9]+(\.[0-9]+)?$"

REPORT_SUMMARY_SQL = f"""
SELECT
    count(*) AS calls,
    coalesce(sum(duration_seconds), 0) AS seconds,
    coalesce(sum(total_tokens), 0) AS tokens,
    coalesce(sum(cost_usd), 0) AS ai_cost_usd,
    coalesce(sum(transcription_cost_usd), 0) AS transcription_cost_usd,
    coalesce(sum(CASE WHEN price ~ '{_PRICE_NUMERIC}' THEN price::numeric ELSE 0 END), 0) AS carrier_cost_usd,
    coalesce(sum(CASE WHEN transferred THEN 1 ELSE 0 END), 0) AS transfers
FROM calls
WHERE started_at >= $1 AND started_at < $2
"""

REPORT_ROWS_SQL = """
SELECT call_uuid, caller, called, started_at, duration_seconds,
       disconnected_by, transferred, total_tokens, cost_usd, price
FROM calls
WHERE started_at >= $1 AND started_at < $2
ORDER BY started_at
"""


def _price_to_float(value: Optional[str]) -> float:
    try:
        return float(value) if value not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id BIGSERIAL PRIMARY KEY,
    call_uuid TEXT UNIQUE NOT NULL,
    conversation_uuid TEXT,
    caller TEXT,
    called TEXT,
    status TEXT,
    started_at TIMESTAMPTZ,
    answered_at TIMESTAMPTZ,
    ended_at TIMESTAMPTZ,
    duration_seconds INTEGER,
    disconnected_by TEXT,
    price TEXT,
    transferred BOOLEAN NOT NULL DEFAULT FALSE,
    transfer_reason TEXT,
    tools JSONB NOT NULL DEFAULT '{}'::jsonb,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    input_text_tokens INTEGER NOT NULL DEFAULT 0,
    input_audio_tokens INTEGER NOT NULL DEFAULT 0,
    cached_text_tokens INTEGER NOT NULL DEFAULT 0,
    cached_audio_tokens INTEGER NOT NULL DEFAULT 0,
    output_text_tokens INTEGER NOT NULL DEFAULT 0,
    output_audio_tokens INTEGER NOT NULL DEFAULT 0,
    transcription_input_tokens INTEGER NOT NULL DEFAULT 0,
    transcription_output_tokens INTEGER NOT NULL DEFAULT 0,
    transcription_seconds NUMERIC(10, 2) NOT NULL DEFAULT 0,
    transcription_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0,
    cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0,
    transcript JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS calls_started_at_idx ON calls (started_at);
CREATE INDEX IF NOT EXISTS calls_caller_idx ON calls (caller);
ALTER TABLE calls ADD COLUMN IF NOT EXISTS input_text_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS input_audio_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS cached_text_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS cached_audio_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS output_text_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS output_audio_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS transcription_input_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS transcription_output_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS transcription_seconds NUMERIC(10, 2) NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS transcription_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN IF NOT EXISTS transcript JSONB NOT NULL DEFAULT '[]'::jsonb;

CREATE TABLE IF NOT EXISTS call_recordings (
    conversation_uuid TEXT PRIMARY KEY,
    recording_uuid TEXT,
    recording_url TEXT,
    size BIGINT,
    start_time TIMESTAMPTZ,
    end_time TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

RECORDING_UPSERT = """
INSERT INTO call_recordings (conversation_uuid, recording_uuid, recording_url, size, start_time, end_time)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (conversation_uuid) DO UPDATE SET
    recording_uuid = EXCLUDED.recording_uuid,
    recording_url = EXCLUDED.recording_url,
    size = EXCLUDED.size,
    start_time = EXCLUDED.start_time,
    end_time = EXCLUDED.end_time
"""

FETCH_RECORDING_SQL = """
SELECT r.recording_url, r.recording_uuid, r.size, r.start_time, r.end_time, r.conversation_uuid
FROM call_recordings r
JOIN calls c ON c.conversation_uuid = r.conversation_uuid
WHERE c.call_uuid = $1
"""


def _parse_ts(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> Optional[int]:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None

UPSERT = """
INSERT INTO calls (
    call_uuid, conversation_uuid, caller, called, status,
    started_at, answered_at, ended_at, duration_seconds,
    disconnected_by, price, transferred, transfer_reason,
    tools, input_tokens, output_tokens, total_tokens,
    input_text_tokens, input_audio_tokens, cached_text_tokens,
    cached_audio_tokens, output_text_tokens, output_audio_tokens, cost_usd,
    transcription_input_tokens, transcription_output_tokens,
    transcription_seconds, transcription_cost_usd, transcript
) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17,
          $18, $19, $20, $21, $22, $23, $24, $25, $26, $27, $28, $29)
ON CONFLICT (call_uuid) DO UPDATE SET
    status = EXCLUDED.status,
    answered_at = EXCLUDED.answered_at,
    ended_at = EXCLUDED.ended_at,
    duration_seconds = EXCLUDED.duration_seconds,
    disconnected_by = EXCLUDED.disconnected_by,
    price = EXCLUDED.price,
    transferred = EXCLUDED.transferred,
    transfer_reason = EXCLUDED.transfer_reason,
    tools = EXCLUDED.tools,
    input_tokens = EXCLUDED.input_tokens,
    output_tokens = EXCLUDED.output_tokens,
    total_tokens = EXCLUDED.total_tokens,
    input_text_tokens = EXCLUDED.input_text_tokens,
    input_audio_tokens = EXCLUDED.input_audio_tokens,
    cached_text_tokens = EXCLUDED.cached_text_tokens,
    cached_audio_tokens = EXCLUDED.cached_audio_tokens,
    output_text_tokens = EXCLUDED.output_text_tokens,
    output_audio_tokens = EXCLUDED.output_audio_tokens,
    cost_usd = EXCLUDED.cost_usd,
    transcription_input_tokens = EXCLUDED.transcription_input_tokens,
    transcription_output_tokens = EXCLUDED.transcription_output_tokens,
    transcription_seconds = EXCLUDED.transcription_seconds,
    transcription_cost_usd = EXCLUDED.transcription_cost_usd,
    transcript = EXCLUDED.transcript
"""


class CallStore:
    """Persists finished calls to PostgreSQL off the hot path.

    Records go through a bounded in-memory queue consumed by a background
    worker, so a slow or unavailable database never blocks call handling:
    saves are retried a few times, then dropped with a warning.
    """

    def __init__(self, settings: Settings, queue_size: int = 1000) -> None:
        self.settings = settings
        self._queue: asyncio.Queue[tuple[CallRecord, int]] = asyncio.Queue(maxsize=queue_size)
        self._worker: Optional[asyncio.Task[None]] = None
        self._pool: Optional[Any] = None

    @property
    def enabled(self) -> bool:
        return bool(self.settings.database_url)

    def enqueue(self, record: CallRecord) -> None:
        if not self.enabled:
            return
        self._put(record, attempt=1)

    def _put(self, record: CallRecord, attempt: int) -> None:
        try:
            self._queue.put_nowait((record, attempt))
        except asyncio.QueueFull:
            metrics.CALL_STORE_SAVES_TOTAL.labels(status="dropped").inc()
            logger.warning("Call store queue full; dropping record for call %s", record.uuid)

    async def start(self) -> None:
        if self.enabled and self._worker is None:
            self._worker = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            record, attempt = await self._queue.get()
            try:
                await self._save(record)
                metrics.CALL_STORE_SAVES_TOTAL.labels(status="saved").inc()
            except asyncio.CancelledError:
                raise
            except Exception:
                if attempt < MAX_SAVE_ATTEMPTS:
                    logger.warning(
                        "Failed to persist call %s (attempt %d/%d); will retry",
                        record.uuid,
                        attempt,
                        MAX_SAVE_ATTEMPTS,
                        exc_info=True,
                    )
                    await asyncio.sleep(2 * attempt)
                    self._put(record, attempt + 1)
                else:
                    metrics.CALL_STORE_SAVES_TOTAL.labels(status="failed").inc()
                    logger.error("Giving up persisting call %s after %d attempts", record.uuid, attempt)
            finally:
                self._queue.task_done()

    async def _get_pool(self) -> Any:
        if self._pool is None:
            import asyncpg

            self._pool = await asyncpg.create_pool(
                dsn=self.settings.database_url,
                min_size=0,
                max_size=2,
                command_timeout=10,
            )
            async with self._pool.acquire() as connection:
                await connection.execute(SCHEMA)
        return self._pool

    async def _save(self, record: CallRecord) -> None:
        pool = await self._get_pool()
        await pool.execute(
            UPSERT,
            record.uuid,
            record.conversation_uuid or None,
            record.caller or None,
            record.called or None,
            record.status,
            record.started_at,
            record.answered_at,
            record.ended_at,
            record.duration_seconds,
            record.disconnected_by,
            record.price,
            record.transferred,
            record.transfer_reason,
            json.dumps(record.tools),
            record.input_tokens,
            record.output_tokens,
            record.total_tokens,
            record.input_text_tokens,
            record.input_audio_tokens,
            record.cached_text_tokens,
            record.cached_audio_tokens,
            record.output_text_tokens,
            record.output_audio_tokens,
            record.cost_usd,
            record.transcription_input_tokens,
            record.transcription_output_tokens,
            record.transcription_seconds,
            record.transcription_cost_usd,
            json.dumps(record.transcript, ensure_ascii=False),
        )

    async def report(self, start: datetime, end: datetime) -> dict[str, Any]:
        """Aggregates and itemizes persisted calls in [start, end) for a statement."""
        pool = await self._get_pool()
        summary = await pool.fetchrow(REPORT_SUMMARY_SQL, start, end)
        rows = await pool.fetch(REPORT_ROWS_SQL, start, end)
        return {
            "summary": {
                "calls": int(summary["calls"]),
                "seconds": int(summary["seconds"]),
                "tokens": int(summary["tokens"]),
                "ai_cost_usd": round(float(summary["ai_cost_usd"]), 6),
                "transcription_cost_usd": round(float(summary["transcription_cost_usd"]), 6),
                "carrier_cost_usd": round(float(summary["carrier_cost_usd"]), 6),
                "transfers": int(summary["transfers"]),
            },
            "calls": [
                {
                    "call_uuid": row["call_uuid"],
                    "caller": row["caller"],
                    "called": row["called"],
                    "started_at": row["started_at"].isoformat() if row["started_at"] else None,
                    "duration_seconds": row["duration_seconds"] or 0,
                    "disconnected_by": row["disconnected_by"],
                    "transferred": bool(row["transferred"]),
                    "total_tokens": row["total_tokens"] or 0,
                    "ai_cost_usd": round(float(row["cost_usd"]), 6) if row["cost_usd"] is not None else 0.0,
                    "carrier_cost_usd": _price_to_float(row["price"]),
                }
                for row in rows
            ],
        }

    async def fetch_transcript(self, call_uuid: str) -> Optional[dict[str, Any]]:
        """Returns the stored conversation for a call, or None if not found."""
        pool = await self._get_pool()
        row = await pool.fetchrow(
            "SELECT call_uuid, caller, called, started_at, transcript FROM calls WHERE call_uuid = $1",
            call_uuid,
        )
        if row is None:
            return None
        transcript = row["transcript"]
        if isinstance(transcript, str):  # asyncpg returns JSONB as text by default
            try:
                transcript = json.loads(transcript)
            except json.JSONDecodeError:
                transcript = []
        return {
            "call_uuid": row["call_uuid"],
            "caller": row["caller"],
            "called": row["called"],
            "started_at": row["started_at"].isoformat() if row["started_at"] else None,
            "transcript": transcript or [],
        }

    async def save_recording(self, payload: dict[str, Any]) -> None:
        """Persists a Vonage recording event, keyed by conversation_uuid so it
        is robust against arriving before or after the call row is written."""
        if not self.enabled:
            return
        conversation_uuid = payload.get("conversation_uuid")
        recording_url = payload.get("recording_url")
        if not conversation_uuid or not recording_url:
            logger.warning("Recording event missing conversation_uuid/recording_url; ignoring")
            return
        try:
            pool = await self._get_pool()
            await pool.execute(
                RECORDING_UPSERT,
                conversation_uuid,
                payload.get("recording_uuid"),
                recording_url,
                _to_int(payload.get("size")),
                _parse_ts(payload.get("start_time")),
                _parse_ts(payload.get("end_time")),
            )
            metrics.CALL_STORE_SAVES_TOTAL.labels(status="saved").inc()
        except Exception:
            metrics.CALL_STORE_SAVES_TOTAL.labels(status="failed").inc()
            logger.error("Failed to persist recording for %s", conversation_uuid, exc_info=True)

    async def fetch_recording(self, call_uuid: str) -> Optional[dict[str, Any]]:
        pool = await self._get_pool()
        row = await pool.fetchrow(FETCH_RECORDING_SQL, call_uuid)
        if row is None:
            return None
        return {
            "recording_url": row["recording_url"],
            "recording_uuid": row["recording_uuid"],
            "size": row["size"],
            "start_time": row["start_time"].isoformat() if row["start_time"] else None,
            "end_time": row["end_time"].isoformat() if row["end_time"] else None,
        }

    async def close(self) -> None:
        if self._worker is not None:
            try:
                await asyncio.wait_for(self._queue.join(), timeout=10)
            except asyncio.TimeoutError:
                logger.warning("Call store shutdown with %d unsaved records", self._queue.qsize())
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
