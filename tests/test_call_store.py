import asyncio
import json

import pytest

from app.call_registry import CallRecord, CallRegistry
from app.call_store import CallStore
from app.settings import Settings


class FakePool:
    def __init__(self, fail_times: int = 0) -> None:
        self.executed: list[tuple] = []
        self.fail_times = fail_times

    async def execute(self, query: str, *args) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("db down")
        self.executed.append((query, args))

    async def close(self) -> None:
        pass


def make_store(fail_times: int = 0, queue_size: int = 1000) -> tuple[CallStore, FakePool]:
    settings = Settings(
        openai_api_key="test",
        database_url="postgresql://user:pass@localhost:5432/voicebot_db",
    )
    store = CallStore(settings, queue_size=queue_size)
    pool = FakePool(fail_times=fail_times)
    store._pool = pool  # noqa: SLF001 — skip real asyncpg connection
    return store, pool


def make_record(**overrides) -> CallRecord:
    defaults = dict(
        uuid="u1",
        caller="17815010100",
        called="17607090100",
        status="completed",
        duration_seconds=42,
        input_tokens=100,
        output_tokens=50,
        total_tokens=150,
        tools={"geocode_address": 2},
    )
    defaults.update(overrides)
    return CallRecord(**defaults)


@pytest.mark.asyncio
async def test_store_disabled_without_database_url() -> None:
    store = CallStore(Settings(openai_api_key="test"))
    assert not store.enabled
    store.enqueue(make_record())
    await store.start()
    assert store._worker is None  # noqa: SLF001
    assert store._queue.empty()  # noqa: SLF001


@pytest.mark.asyncio
async def test_store_persists_enqueued_record() -> None:
    store, pool = make_store()
    await store.start()
    store.enqueue(make_record())
    await asyncio.wait_for(store._queue.join(), timeout=2)  # noqa: SLF001

    assert len(pool.executed) == 1
    _, args = pool.executed[0]
    assert args[0] == "u1"
    assert args[8] == 42  # duration_seconds
    assert json.loads(args[13]) == {"geocode_address": 2}
    assert args[14:17] == (100, 50, 150)
    await store.close()


@pytest.mark.asyncio
async def test_store_retries_then_succeeds() -> None:
    store, pool = make_store(fail_times=1)
    await store.start()
    store.enqueue(make_record())

    # first attempt fails, retry is scheduled after backoff
    for _ in range(60):
        if pool.executed:
            break
        await asyncio.sleep(0.1)
    assert len(pool.executed) == 1
    await store.close()


@pytest.mark.asyncio
async def test_store_drops_when_queue_is_full() -> None:
    store, _ = make_store(queue_size=1)
    store.enqueue(make_record(uuid="a"))
    store.enqueue(make_record(uuid="b"))  # dropped, no exception
    assert store._queue.qsize() == 1  # noqa: SLF001


def test_registry_accumulates_usage_and_fires_on_completed() -> None:
    saved: list[CallRecord] = []
    registry = CallRegistry(on_completed=saved.append)
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})

    registry.record_usage("u1", {"input_tokens": 100, "output_tokens": 40, "total_tokens": 140})
    registry.record_usage("u1", {"input_tokens": 60, "output_tokens": 10, "total_tokens": 70})
    registry.record_usage(None, {"total_tokens": 999})  # ignored
    registry.record_usage("ghost", {"total_tokens": 999})  # ignored

    registry.handle_vonage_event({"uuid": "u1", "status": "completed", "duration": "33"})

    assert len(saved) == 1
    record = saved[0]
    assert record.input_tokens == 160
    assert record.output_tokens == 50
    assert record.total_tokens == 210
    assert record.duration_seconds == 33


def test_registry_survives_failing_on_completed_callback() -> None:
    def boom(record: CallRecord) -> None:
        raise RuntimeError("db exploded")

    registry = CallRegistry(on_completed=boom)
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})
    registry.handle_vonage_event({"uuid": "u1", "status": "completed", "duration": "5"})

    assert registry.history[0].uuid == "u1"


def test_registry_computes_cost_from_token_details() -> None:
    registry = CallRegistry(
        pricing={
            "input_text": 4.0,
            "input_audio": 32.0,
            "cached_text": 0.40,
            "cached_audio": 0.40,
            "output_text": 16.0,
            "output_audio": 64.0,
        }
    )
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})

    registry.record_usage(
        "u1",
        {
            "input_tokens": 1500,
            "output_tokens": 500,
            "total_tokens": 2000,
            "input_token_details": {
                "text_tokens": 1000,
                "audio_tokens": 500,
                "cached_tokens": 300,
                "cached_tokens_details": {"text_tokens": 200, "audio_tokens": 100},
            },
            "output_token_details": {"text_tokens": 100, "audio_tokens": 400},
        },
    )

    record = registry.active["u1"]
    # fresh text 800*4 + fresh audio 400*32 + cached text 200*0.4 + cached audio
    # 100*0.4 + out text 100*16 + out audio 400*64 = 43_320 / 1M
    assert record.cost_usd == pytest.approx(0.04332)
    assert record.input_audio_tokens == 500
    assert record.cached_audio_tokens == 100

    # second response accumulates
    registry.record_usage(
        "u1",
        {
            "input_tokens": 100,
            "output_tokens": 100,
            "total_tokens": 200,
            "input_token_details": {"text_tokens": 100, "audio_tokens": 0},
            "output_token_details": {"text_tokens": 0, "audio_tokens": 100},
        },
    )
    assert registry.active["u1"].cost_usd == pytest.approx(0.04332 + (100 * 4.0 + 100 * 64.0) / 1e6)


def test_registry_snapshot_includes_cost_today() -> None:
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})
    registry.record_usage(
        "u1",
        {
            "total_tokens": 1000,
            "input_token_details": {"text_tokens": 0, "audio_tokens": 500},
            "output_token_details": {"text_tokens": 0, "audio_tokens": 500},
        },
    )
    registry.handle_vonage_event({"uuid": "u1", "status": "completed", "duration": "10"})

    stats = registry.snapshot()["stats"]
    assert stats["tokens_today"] == 1000
    assert stats["cost_today_usd"] == pytest.approx((500 * 32.0 + 500 * 64.0) / 1e6, abs=1e-4)


@pytest.mark.asyncio
async def test_store_persists_token_details_and_cost() -> None:
    store, pool = make_store()
    await store.start()
    store.enqueue(
        make_record(
            input_text_tokens=10,
            input_audio_tokens=20,
            cached_text_tokens=1,
            cached_audio_tokens=2,
            output_text_tokens=30,
            output_audio_tokens=40,
            cost_usd=0.012345,
        )
    )
    await asyncio.wait_for(store._queue.join(), timeout=2)  # noqa: SLF001

    _, args = pool.executed[0]
    assert args[17:23] == (10, 20, 1, 2, 30, 40)
    assert args[23] == 0.012345
    await store.close()


def test_registry_adds_transcription_cost_token_based() -> None:
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})

    registry.record_transcription_usage(
        "u1",
        {"type": "tokens", "input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200},
    )
    record = registry.active["u1"]
    # 1000*3.0 + 200*5.0 = 4000 / 1M
    assert record.transcription_cost_usd == pytest.approx(0.004)
    assert record.cost_usd == pytest.approx(0.004)
    assert record.transcription_input_tokens == 1000

    # realtime usage adds on top, keeping the transcription parcel
    registry.record_usage(
        "u1",
        {
            "total_tokens": 100,
            "input_token_details": {"text_tokens": 0, "audio_tokens": 0},
            "output_token_details": {"text_tokens": 0, "audio_tokens": 100},
        },
    )
    assert registry.active["u1"].cost_usd == pytest.approx(0.004 + (100 * 64.0) / 1e6)


def test_registry_adds_transcription_cost_duration_based() -> None:
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})

    registry.record_transcription_usage("u1", {"type": "duration", "seconds": 90})
    record = registry.active["u1"]
    # 90s = 1.5 min * 0.006
    assert record.transcription_cost_usd == pytest.approx(0.009)
    assert record.transcription_seconds == 90


@pytest.mark.asyncio
async def test_store_persists_transcription_fields() -> None:
    store, pool = make_store()
    await store.start()
    store.enqueue(
        make_record(
            transcription_input_tokens=1000,
            transcription_output_tokens=200,
            transcription_seconds=12.5,
            transcription_cost_usd=0.004,
        )
    )
    await asyncio.wait_for(store._queue.join(), timeout=2)  # noqa: SLF001

    _, args = pool.executed[0]
    assert args[24:28] == (1000, 200, 12.5, 0.004)
    await store.close()


def test_registry_uses_per_minute_pricing_when_configured() -> None:
    registry = CallRegistry(pricing={"per_minute": 0.05})
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})
    # token usage may still arrive but billing is per minute
    registry.record_usage(
        "u1",
        {
            "total_tokens": 5000,
            "input_token_details": {"text_tokens": 0, "audio_tokens": 2000},
            "output_token_details": {"text_tokens": 0, "audio_tokens": 3000},
        },
    )
    registry.handle_vonage_event({"uuid": "u1", "status": "completed", "duration": "90"})

    record = registry.history[0]
    assert record.cost_usd == pytest.approx(0.075)  # 1.5 min * $0.05
    assert record.total_tokens == 5000  # tokens still tracked for reports


def test_registry_sweeps_orphaned_active_records() -> None:
    import time as _time

    registry = CallRegistry(stale_active_seconds=0)  # everything older than "now" is stale
    registry.handle_vonage_event({"uuid": "orphan", "from": "a", "to": "b", "status": "answered"})
    assert "orphan" in registry.active
    assert registry._find_record("orphan") is not None

    _time.sleep(0.01)  # ensure updated_at is in the past relative to the next sweep
    version_before = registry.version
    swept = registry.sweep_stale()

    assert swept == 1
    assert registry.active == {}
    assert registry._find_record("orphan") is None  # also gone from the index
    assert registry.version > version_before


def test_registry_keeps_fresh_active_records_when_sweeping() -> None:
    registry = CallRegistry(stale_active_seconds=3600)
    registry.handle_vonage_event({"uuid": "live", "from": "a", "to": "b", "status": "answered"})
    assert registry.sweep_stale() == 0
    assert "live" in registry.active


def test_handle_event_sweeps_opportunistically() -> None:
    import time as _time

    registry = CallRegistry(stale_active_seconds=0)
    registry.handle_vonage_event({"uuid": "orphan", "from": "a", "to": "b", "status": "answered"})
    _time.sleep(0.01)
    # a later, unrelated event triggers the opportunistic sweep
    registry.handle_vonage_event({"uuid": "fresh", "from": "c", "to": "d", "status": "answered"})

    assert "orphan" not in registry.active
    assert "fresh" in registry.active


def test_registry_records_transcript_without_bumping_version() -> None:
    registry = CallRegistry()
    registry.handle_vonage_event({"uuid": "u1", "from": "a", "to": "b", "status": "answered"})
    version_before = registry.version

    registry.record_transcript("u1", "user", "I need a tow")
    registry.record_transcript("u1", "assistant", "Where are you?")
    registry.record_transcript("u1", "user", "")  # ignored
    registry.record_transcript(None, "user", "x")  # ignored
    registry.record_transcript("ghost", "user", "x")  # ignored

    record = registry.active["u1"]
    assert [(t["role"], t["text"]) for t in record.transcript] == [
        ("user", "I need a tow"),
        ("assistant", "Where are you?"),
    ]
    # transcript must not appear in the SSE snapshot, nor trigger a push
    assert "transcript" not in registry.snapshot()["active"][0]
    assert registry.version == version_before


@pytest.mark.asyncio
async def test_store_persists_transcript_with_call() -> None:
    store, pool = make_store()
    await store.start()
    store.enqueue(
        make_record(transcript=[{"role": "user", "text": "olá", "ts": "2026-06-13T10:00:00+00:00"}])
    )
    await asyncio.wait_for(store._queue.join(), timeout=2)  # noqa: SLF001

    _, args = pool.executed[0]
    assert json.loads(args[28]) == [{"role": "user", "text": "olá", "ts": "2026-06-13T10:00:00+00:00"}]
    await store.close()


class FakeTranscriptPool:
    def __init__(self, row):
        self._row = row

    async def fetchrow(self, sql, *args):
        return self._row


@pytest.mark.asyncio
async def test_store_fetch_transcript_parses_jsonb_text() -> None:
    store, _ = make_store()
    # asyncpg returns JSONB as a JSON string by default
    store._pool = FakeTranscriptPool(  # noqa: SLF001
        {
            "call_uuid": "u1",
            "caller": "17815010100",
            "called": "17607090100",
            "started_at": None,
            "transcript": '[{"role": "user", "text": "hi"}]',
        }
    )
    data = await store.fetch_transcript("u1")
    assert data["caller"] == "17815010100"
    assert data["transcript"] == [{"role": "user", "text": "hi"}]


@pytest.mark.asyncio
async def test_store_fetch_transcript_missing_returns_none() -> None:
    store, _ = make_store()
    store._pool = FakeTranscriptPool(None)  # noqa: SLF001
    assert await store.fetch_transcript("nope") is None


class FakeRecordingPool:
    def __init__(self, row=None):
        self.executed = []
        self._row = row

    async def execute(self, sql, *args):
        self.executed.append((sql, args))

    async def fetchrow(self, sql, *args):
        return self._row


@pytest.mark.asyncio
async def test_store_save_recording_upserts_by_conversation() -> None:
    store, _ = make_store()
    pool = FakeRecordingPool()
    store._pool = pool  # noqa: SLF001
    await store.save_recording(
        {
            "conversation_uuid": "CON-1",
            "recording_uuid": "rec-1",
            "recording_url": "https://api.nexmo.com/v1/files/rec-1",
            "size": "20480",
            "start_time": "2026-06-13T10:00:00Z",
            "end_time": "2026-06-13T10:03:00Z",
        }
    )
    assert len(pool.executed) == 1
    _, args = pool.executed[0]
    assert args[0] == "CON-1"
    assert args[2].endswith("rec-1")
    assert args[3] == 20480  # size parsed to int
    assert args[4] is not None and args[4].year == 2026  # start_time parsed (Z handled)


@pytest.mark.asyncio
async def test_store_save_recording_ignores_incomplete_payload() -> None:
    store, _ = make_store()
    pool = FakeRecordingPool()
    store._pool = pool  # noqa: SLF001
    await store.save_recording({"conversation_uuid": "CON-1"})  # no url
    await store.save_recording({"recording_url": "x"})  # no conversation
    assert pool.executed == []


@pytest.mark.asyncio
async def test_store_save_recording_noop_when_disabled() -> None:
    store = CallStore(Settings(openai_api_key="test"))  # no DATABASE_URL
    await store.save_recording({"conversation_uuid": "CON-1", "recording_url": "x"})
    # nothing to assert beyond not raising / not creating a pool
    assert store._pool is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_store_fetch_recording_returns_metadata() -> None:
    store, _ = make_store()
    store._pool = FakeRecordingPool(  # noqa: SLF001
        row={
            "recording_url": "https://api.nexmo.com/v1/files/rec-1",
            "recording_uuid": "rec-1",
            "size": 20480,
            "start_time": None,
            "end_time": None,
            "conversation_uuid": "CON-1",
        }
    )
    data = await store.fetch_recording("call-1")
    assert data["recording_uuid"] == "rec-1"
    assert data["size"] == 20480


@pytest.mark.asyncio
async def test_store_fetch_recording_missing_returns_none() -> None:
    store, _ = make_store()
    store._pool = FakeRecordingPool(row=None)  # noqa: SLF001
    assert await store.fetch_recording("nope") is None
