from __future__ import annotations

import logging
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# USD per 1M tokens; matches the Settings defaults for gpt-realtime.
DEFAULT_PRICING = {
    "input_text": 4.0,
    "input_audio": 32.0,
    "cached_text": 0.40,
    "cached_audio": 0.40,
    "output_text": 16.0,
    "output_audio": 64.0,
    "transcription_input": 3.0,
    "transcription_output": 5.0,
    "transcription_per_minute": 0.006,
}


# No real call survives the 1h duration cap; an active record older than this
# is an orphan (missed "completed" webhook, crash mid-call) and is swept so the
# in-memory `active` map can't grow without bound.
STALE_ACTIVE_SECONDS = 4 * 3600


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


@dataclass
class CallRecord:
    uuid: str
    conversation_uuid: str = ""
    caller: str = ""
    called: str = ""
    status: str = "started"
    started_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    duration_seconds: Optional[int] = None
    disconnected_by: Optional[str] = None
    price: Optional[str] = None
    transferred: bool = False
    transfer_reason: Optional[str] = None
    tools: dict[str, int] = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    input_text_tokens: int = 0
    input_audio_tokens: int = 0
    cached_text_tokens: int = 0
    cached_audio_tokens: int = 0
    output_text_tokens: int = 0
    output_audio_tokens: int = 0
    transcription_input_tokens: int = 0
    transcription_output_tokens: int = 0
    transcription_seconds: float = 0.0
    transcription_cost_usd: float = 0.0
    cost_usd: float = 0.0
    transcript: list[dict[str, Any]] = field(default_factory=list)
    updated_at: datetime = field(default_factory=_now)

    def to_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        # The transcript can be large; it is persisted with the call but kept
        # out of the dashboard/SSE snapshot to avoid bloating every push.
        payload.pop("transcript", None)
        for key in ("started_at", "answered_at", "ended_at", "updated_at"):
            payload[key] = _iso(payload[key])
        return payload


class CallRegistry:
    """In-memory view of active and recent calls, fed by Vonage webhooks.

    Only the inbound (caller) leg is tracked; the WebSocket leg duplicates the
    same conversation and is filtered out by its ws:// destination.
    """

    def __init__(
        self,
        history_limit: int = 200,
        on_completed: Optional[Callable[[CallRecord], None]] = None,
        pricing: Optional[dict[str, float]] = None,
        stale_active_seconds: int = STALE_ACTIVE_SECONDS,
    ) -> None:
        self.stale_active_seconds = stale_active_seconds
        self.active: dict[str, CallRecord] = {}
        self.history: deque[CallRecord] = deque(maxlen=history_limit)
        self.on_completed = on_completed
        self.pricing = {**DEFAULT_PRICING, **(pricing or {})}
        self.tool_usage: dict[str, dict[str, Any]] = {}
        # mcp_call items can surface on more than one Realtime event; count
        # each item id once.
        self._counted_tool_items: set[str] = set()
        # uuid -> record covering both active and history, so lookups are O(1)
        # instead of scanning the history deque on every token/tool event.
        self._index: dict[str, CallRecord] = {}
        # Bumped on every mutation; the SSE stream recomputes and pushes a
        # snapshot only when this changes, so an idle dashboard costs nothing.
        self.version = 0

    def sweep_stale(self) -> int:
        """Drops orphaned active records (no 'completed' webhook ever arrived).

        Bounds the active map: without this a missed completion webhook would
        leak a record forever. Called opportunistically whenever events flow.
        """
        cutoff = _now().timestamp() - self.stale_active_seconds
        stale = [
            uuid
            for uuid, record in self.active.items()
            if (record.updated_at.timestamp() if record.updated_at else 0) < cutoff
        ]
        for uuid in stale:
            self.active.pop(uuid, None)
            self._index.pop(uuid, None)
        if stale:
            logger.warning("Swept %d orphaned active call(s): %s", len(stale), stale)
            self.version += 1
        return len(stale)

    def handle_vonage_event(self, payload: dict[str, Any]) -> None:
        self.sweep_stale()
        call_uuid = payload.get("uuid")
        if not call_uuid or str(payload.get("to", "")).startswith("ws"):
            return

        status = payload.get("status") or ""
        record = self.active.get(call_uuid)
        if record is None:
            if status == "completed":
                # Completion for a call we never saw start; ignore.
                return
            record = CallRecord(uuid=call_uuid, started_at=_now())
            self.active[call_uuid] = record
            self._index[call_uuid] = record

        record.updated_at = _now()
        record.conversation_uuid = payload.get("conversation_uuid") or record.conversation_uuid
        record.caller = payload.get("from") or record.caller
        record.called = payload.get("to") or record.called
        if status:
            record.status = status

        if status == "answered" and record.answered_at is None:
            record.answered_at = _now()
        if status == "completed":
            record.ended_at = _now()
            record.disconnected_by = payload.get("disconnected_by")
            record.price = payload.get("price")
            duration = payload.get("duration")
            try:
                record.duration_seconds = int(duration) if duration is not None else None
            except (TypeError, ValueError):
                record.duration_seconds = None
            # Per-minute providers (Grok Voice) bill by duration, not tokens.
            per_minute = self.pricing.get("per_minute")
            if per_minute and record.duration_seconds:
                record.cost_usd = round(record.duration_seconds / 60 * per_minute, 6)
            # appendleft on a full deque drops the oldest; evict it from the index.
            if len(self.history) == self.history.maxlen:
                self._index.pop(self.history[-1].uuid, None)
            self.history.appendleft(self.active.pop(call_uuid))
            if self.on_completed is not None:
                try:
                    self.on_completed(record)
                except Exception:  # persistence must never break webhook handling
                    logger.warning("on_completed callback failed for call %s", call_uuid, exc_info=True)
        self.version += 1

    def handle_answer(self, call_uuid: str, caller: str, called: str) -> None:
        record = self.active.get(call_uuid)
        if record is None:
            record = CallRecord(uuid=call_uuid, started_at=_now())
            self.active[call_uuid] = record
            self._index[call_uuid] = record
        record.caller = caller or record.caller
        record.called = called or record.called
        record.updated_at = _now()
        self.version += 1

    def mark_transferred(self, call_uuid: str, reason: str = "") -> None:
        record = self._find_record(call_uuid)
        if record is None:
            return
        record.transferred = True
        record.transfer_reason = reason or None
        record.updated_at = _now()
        self.version += 1

    def _find_record(self, call_uuid: str) -> Optional[CallRecord]:
        return self._index.get(call_uuid)

    def record_tool_call(
        self,
        name: str,
        *,
        status: str = "completed",
        call_uuid: Optional[str] = None,
        item_id: Optional[str] = None,
    ) -> None:
        if not name:
            return
        if item_id:
            if item_id in self._counted_tool_items:
                return
            if len(self._counted_tool_items) > 5000:
                self._counted_tool_items.clear()
            self._counted_tool_items.add(item_id)

        entry = self.tool_usage.setdefault(name, {"count": 0, "failed": 0, "last_used_at": None})
        entry["count"] += 1
        if status == "failed":
            entry["failed"] += 1
        entry["last_used_at"] = _iso(_now())

        if call_uuid:
            record = self._find_record(call_uuid)
            if record is not None:
                record.tools[name] = record.tools.get(name, 0) + 1
                record.updated_at = _now()
        self.version += 1

    def record_transcript(self, call_uuid: Optional[str], role: str, text: str) -> None:
        """Appends a transcript line to the call, persisted with the record at
        completion. Does not bump `version` — the transcript is excluded from
        the snapshot, so this never triggers an SSE push."""
        if not call_uuid or not text:
            return
        record = self._find_record(call_uuid)
        if record is None:
            return
        record.transcript.append({"role": role, "text": text, "ts": _iso(_now())})
        record.updated_at = _now()

    def record_usage(self, call_uuid: Optional[str], usage: dict[str, Any]) -> None:
        if not call_uuid:
            return
        record = self._find_record(call_uuid)
        if record is None:
            return
        record.input_tokens += int(usage.get("input_tokens") or 0)
        record.output_tokens += int(usage.get("output_tokens") or 0)
        record.total_tokens += int(usage.get("total_tokens") or 0)

        input_details = usage.get("input_token_details") or {}
        output_details = usage.get("output_token_details") or {}
        cached_details = input_details.get("cached_tokens_details") or {}
        record.input_text_tokens += int(input_details.get("text_tokens") or 0)
        record.input_audio_tokens += int(input_details.get("audio_tokens") or 0)
        record.cached_text_tokens += int(cached_details.get("text_tokens") or 0)
        record.cached_audio_tokens += int(cached_details.get("audio_tokens") or 0)
        record.output_text_tokens += int(output_details.get("text_tokens") or 0)
        record.output_audio_tokens += int(output_details.get("audio_tokens") or 0)

        record.cost_usd = self._compute_cost(record)
        record.updated_at = _now()
        self.version += 1

    def record_transcription_usage(self, call_uuid: Optional[str], usage: dict[str, Any]) -> None:
        if not call_uuid:
            return
        record = self._find_record(call_uuid)
        if record is None:
            return
        if usage.get("type") == "duration":
            record.transcription_seconds += float(usage.get("seconds") or 0)
        else:
            record.transcription_input_tokens += int(usage.get("input_tokens") or 0)
            record.transcription_output_tokens += int(usage.get("output_tokens") or 0)
        record.cost_usd = self._compute_cost(record)
        record.updated_at = _now()
        self.version += 1

    def _compute_cost(self, record: CallRecord) -> float:
        # input text/audio counts include the cached portion, billed separately.
        fresh_text = max(0, record.input_text_tokens - record.cached_text_tokens)
        fresh_audio = max(0, record.input_audio_tokens - record.cached_audio_tokens)
        realtime_cost = (
            fresh_text * self.pricing["input_text"]
            + fresh_audio * self.pricing["input_audio"]
            + record.cached_text_tokens * self.pricing["cached_text"]
            + record.cached_audio_tokens * self.pricing["cached_audio"]
            + record.output_text_tokens * self.pricing["output_text"]
            + record.output_audio_tokens * self.pricing["output_audio"]
        ) / 1_000_000
        transcription_cost = (
            record.transcription_input_tokens * self.pricing["transcription_input"]
            + record.transcription_output_tokens * self.pricing["transcription_output"]
        ) / 1_000_000 + (record.transcription_seconds / 60) * self.pricing["transcription_per_minute"]
        record.transcription_cost_usd = round(transcription_cost, 6)
        return round(realtime_cost + transcription_cost, 6)

    def snapshot(self) -> dict[str, Any]:
        today = _now().date()
        completed_today = [
            record for record in self.history if record.ended_at and record.ended_at.date() == today
        ]
        durations = [r.duration_seconds for r in completed_today if r.duration_seconds]
        today_records = completed_today + list(self.active.values())
        return {
            "now": _iso(_now()),
            "active": [record.to_payload() for record in self.active.values()],
            "recent": [record.to_payload() for record in self.history],
            "tools": sorted(
                ({"name": name, **data} for name, data in self.tool_usage.items()),
                key=lambda item: item["count"],
                reverse=True,
            ),
            "stats": {
                "active_count": len(self.active),
                "completed_today": len(completed_today),
                "transferred_today": sum(
                    1 for r in completed_today if r.transferred
                ) + sum(1 for r in self.active.values() if r.transferred),
                "avg_duration_seconds": round(sum(durations) / len(durations)) if durations else 0,
                "tokens_today": sum(r.total_tokens for r in today_records),
                "cost_today_usd": round(sum(r.cost_usd for r in today_records), 4),
            },
        }
