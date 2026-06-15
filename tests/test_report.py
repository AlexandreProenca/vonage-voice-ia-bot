from datetime import datetime, timezone

import pytest

from app import report
from app.call_store import CallStore
from app.settings import Settings

UTC = timezone.utc


# --- period parsing ---

def test_parse_period_defaults_to_current_month() -> None:
    now = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    start, end = report.parse_period(None, None, now=now)
    assert start == datetime(2026, 6, 1, tzinfo=UTC)
    assert end == datetime(2026, 7, 1, tzinfo=UTC)


def test_parse_period_explicit_range_is_inclusive_of_to() -> None:
    start, end = report.parse_period("2026-06-01", "2026-06-30")
    assert start == datetime(2026, 6, 1, tzinfo=UTC)
    assert end == datetime(2026, 7, 1, tzinfo=UTC)  # to + 1 day


def test_parse_period_december_rolls_year() -> None:
    now = datetime(2026, 12, 5, tzinfo=UTC)
    _, end = report.parse_period(None, None, now=now)
    assert end == datetime(2027, 1, 1, tzinfo=UTC)


def test_parse_period_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        report.parse_period("not-a-date", "2026-06-30")
    with pytest.raises(ValueError):
        report.parse_period("2026-06-30", "2026-06-01")  # end before start


# --- rendering ---

def _sample_data() -> dict:
    return {
        "summary": {
            "calls": 1,
            "seconds": 75,
            "tokens": 1000,
            "ai_cost_usd": 0.030,
            "transcription_cost_usd": 0.001,
            "carrier_cost_usd": 0.002,
            "transfers": 1,
        },
        "calls": [
            {
                "call_uuid": "u1",
                "caller": "17815010100",
                "called": "17607090100",
                "started_at": "2026-06-12T13:00:00+00:00",
                "duration_seconds": 75,
                "disconnected_by": "user",
                "transferred": True,
                "total_tokens": 1000,
                "ai_cost_usd": 0.030,
                "carrier_cost_usd": 0.002,
            }
        ],
    }


def test_build_statement_csv_has_header_and_rows() -> None:
    out = report.build_statement_csv(_sample_data())
    assert "data_hora,origem,destino" in out
    assert "17815010100" in out
    assert "total_usd" in out.splitlines()[0]
    # total = carrier + ai
    assert "0.032000" in out


def test_build_statement_html_includes_account_and_calls() -> None:
    start, end = report.parse_period("2026-06-01", "2026-06-30")
    account = {"holder": "Bass Towing Service", "document": "12.345.678/0001-90", "line": "17607090100", "address": "Boston, MA"}
    html = report.build_statement_html(account, _sample_data(), start, end, "US$")
    assert "Conta de Chamadas" in html
    assert "Bass Towing Service" in html
    assert "12.345.678/0001-90" in html
    assert "+17607090100" in html
    assert "+17815010100" in html
    assert "01/06/2026 a 30/06/2026" in html
    assert "Transferida" in html


def test_build_statement_html_escapes_holder() -> None:
    start, end = report.parse_period("2026-06-01", "2026-06-30")
    account = {"holder": "<script>x</script>", "document": "", "line": "1", "address": ""}
    html = report.build_statement_html(account, _sample_data(), start, end, "US$")
    assert "<script>x</script>" not in html
    assert "&lt;script&gt;" in html


# --- CallStore.report aggregation ---

class FakeReportPool:
    def __init__(self, summary: dict, rows: list[dict]) -> None:
        self._summary = summary
        self._rows = rows

    async def fetchrow(self, sql: str, *args) -> dict:
        return self._summary

    async def fetch(self, sql: str, *args) -> list[dict]:
        return self._rows


@pytest.mark.asyncio
async def test_callstore_report_aggregates_and_handles_bad_price() -> None:
    settings = Settings(openai_api_key="test", database_url="postgresql://u:p@h:5432/db")
    store = CallStore(settings)
    store._pool = FakeReportPool(  # noqa: SLF001
        summary={
            "calls": 2,
            "seconds": 100,
            "tokens": 5000,
            "ai_cost_usd": 0.05,
            "transcription_cost_usd": 0.002,
            "carrier_cost_usd": 0.004,
            "transfers": 1,
        },
        rows=[
            {
                "call_uuid": "u1",
                "caller": "a",
                "called": "b",
                "started_at": datetime(2026, 6, 12, 13, 0, tzinfo=UTC),
                "duration_seconds": 60,
                "disconnected_by": "user",
                "transferred": False,
                "total_tokens": 3000,
                "cost_usd": 0.03,
                "price": "0.002000",
            },
            {
                "call_uuid": "u2",
                "caller": "c",
                "called": "d",
                "started_at": None,
                "duration_seconds": None,
                "disconnected_by": None,
                "transferred": True,
                "total_tokens": None,
                "cost_usd": None,
                "price": None,  # missing carrier price must not crash
            },
        ],
    )

    data = await store.report(datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC))

    assert data["summary"]["calls"] == 2
    assert data["summary"]["transfers"] == 1
    assert data["calls"][0]["carrier_cost_usd"] == 0.002
    assert data["calls"][0]["ai_cost_usd"] == 0.03
    assert data["calls"][1]["carrier_cost_usd"] == 0.0
    assert data["calls"][1]["ai_cost_usd"] == 0.0
    assert data["calls"][1]["duration_seconds"] == 0
    assert data["calls"][1]["started_at"] is None
