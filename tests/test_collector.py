"""Tests for collector.py and Phase 2 CLI subcommands (collect validation, gaps)."""

import json
from pathlib import Path

import pytest

from sauh.cli import EXIT_OK, EXIT_RUNTIME, EXIT_USAGE, main
from sauh.collector import (
    Collector,
    backfill,
    backfill_funding,
    check_gaps,
    drop_forming,
    update,
)
from sauh.hl_info import HOUR_MS, InfoClient, RateLimiter
from sauh.store import connect, load_candles, load_funding


def _raw_candle(coin: str, interval: str, t: int, step: int = HOUR_MS) -> dict:
    return {
        "t": t,
        "T": t + step - 1,
        "s": coin,
        "i": interval,
        "o": "100.0",
        "h": "105.0",
        "l": "95.0",
        "c": "102.0",
        "v": "10.0",
        "n": 5,
    }


def _raw_funding(coin: str, t: int, rate: str = "0.0000125") -> dict:
    return {"coin": coin, "time": t, "fundingRate": rate, "premium": "0.00001"}


def test_backfill_drops_still_forming_bar_and_is_idempotent(tmp_path: Path) -> None:
    t0 = 1_700_000_000_000 - (1_700_000_000_000 % HOUR_MS)
    # 3 closed bars + 1 still-forming bar whose close_t > now_ms
    raw = [_raw_candle("BTC", "1h", t0 + i * HOUR_MS) for i in range(4)]
    now = t0 + 3 * HOUR_MS + 10_000  # 10s into the 4th bar

    con = connect(str(tmp_path / "c.db"))
    client = InfoClient(lambda p: raw, sleep=lambda s: None)

    n1 = backfill(con, client, "BTC", "1h", now_ms=now)
    assert n1 == 3
    got = load_candles(con, "BTC", "1h")
    assert len(got) == 3 and all(c.close_t < now for c in got)

    # Re-running leaves row count identical
    n2 = backfill(con, client, "BTC", "1h", now_ms=now)
    assert n2 == 3
    assert len(load_candles(con, "BTC", "1h")) == 3


def test_drop_forming_boundary() -> None:
    t0 = 1_700_000_000_000
    client = InfoClient(lambda p: [_raw_candle("BTC", "1h", t0)], sleep=lambda s: None)
    candles = client.candles("BTC", "1h", t0, t0 + HOUR_MS)
    assert drop_forming(candles, candles[0].close_t) == []  # exact boundary still not strictly <
    assert len(drop_forming(candles, candles[0].close_t + 1)) == 1


def test_update_resumes_from_latest_and_skips_when_current(tmp_path: Path) -> None:
    t0 = 1_700_000_000_000 - (1_700_000_000_000 % HOUR_MS)
    calls: list[dict] = []

    def transport(payload: dict) -> list[dict]:
        calls.append(payload)
        start = payload["req"]["startTime"]
        end = payload["req"]["endTime"]
        bars = []
        t = max(t0, start - (start % HOUR_MS))
        while t <= end:
            bars.append(_raw_candle("SOL", "1h", t))
            t += HOUR_MS
        return bars

    con = connect(str(tmp_path / "u.db"))
    client = InfoClient(transport, sleep=lambda s: None)

    # Initial update delegates to backfill (3 closed bars)
    now1 = t0 + 3 * HOUR_MS + 5_000
    assert update(con, client, "SOL", "1h", now_ms=now1) == 3
    assert len(load_candles(con, "SOL", "1h")) == 3
    assert len(calls) == 1

    # Same hour -> no new closed bar -> skips API call
    assert update(con, client, "SOL", "1h", now_ms=t0 + 3 * HOUR_MS - 1) == 0
    assert len(calls) == 1

    # Two hours later -> resumes from latest_time
    now2 = t0 + 5 * HOUR_MS + 5_000
    update(con, client, "SOL", "1h", now_ms=now2)
    assert calls[-1]["req"]["startTime"] == t0 + 2 * HOUR_MS
    assert len(load_candles(con, "SOL", "1h")) == 5


def test_backfill_funding_paginates_and_resumes_idempotently(tmp_path: Path) -> None:
    t0 = 1_700_000_000_000
    all_rows = [_raw_funding("ETH", t0 + i * HOUR_MS) for i in range(12)]
    calls: list[int] = []

    def transport(payload: dict) -> list[dict]:
        calls.append(payload["startTime"])
        return [
            r
            for r in all_rows
            if payload["startTime"] <= r["time"] <= payload.get("endTime", 10**18)
        ][:5]  # server page cap = 5

    con = connect(str(tmp_path / "f.db"))
    client = InfoClient(transport, sleep=lambda s: None)

    n1 = backfill_funding(con, client, "ETH", start_ms=t0, end_ms=t0 + 11 * HOUR_MS)
    assert n1 == 12
    assert len(load_funding(con, "ETH")) == 12

    # Second run with no new funding -> resumes at last+1 > end -> 0 rows, 0 extra calls
    before = len(calls)
    n2 = backfill_funding(con, client, "ETH", end_ms=t0 + 11 * HOUR_MS)
    assert n2 == 0 and len(calls) == before
    assert len(load_funding(con, "ETH")) == 12


def test_backfill_funding_earlier_fills_older_history(tmp_path: Path) -> None:
    now = 1_700_000_000_000
    # 5 days of hourly rows (120 hours)
    start_5d = now - 5 * 24 * HOUR_MS
    all_rows = [_raw_funding("BTC", start_5d + i * HOUR_MS) for i in range(120)]

    def transport(payload: dict) -> list[dict]:
        return [
            r
            for r in all_rows
            if payload["startTime"] <= r["time"] <= payload.get("endTime", 10**18)
        ][:25]

    con = connect(str(tmp_path / "older.db"))
    client = InfoClient(transport, sleep=lambda s: None)

    # First collect only last 1 day (24 rows)
    backfill_funding(con, client, "BTC", now_ms=now, default_days=1)
    assert len(load_funding(con, "BTC")) == 24

    # Now expand to 5 days with backfill_earlier=True -> fills the missing earlier 96 hours
    n_added = backfill_funding(
        con, client, "BTC", now_ms=now, default_days=5, backfill_earlier=True
    )
    assert n_added == 96
    assert len(load_funding(con, "BTC")) == 120
    con.close()


def test_collector_tracks_rate_limit_weight(tmp_path: Path) -> None:
    t0 = 1_700_000_000_000 - (1_700_000_000_000 % HOUR_MS)
    now = t0 + 2 * HOUR_MS + 1000

    def transport(payload: dict) -> list[dict]:
        if payload["type"] == "candleSnapshot":
            c = payload["req"]["coin"]
            iv = payload["req"]["interval"]
            return [_raw_candle(c, iv, t0), _raw_candle(c, iv, t0 + HOUR_MS)]
        return [_raw_funding(payload["coin"], t0)]

    rl = RateLimiter(500.0, clock=lambda: 0.0, sleep=lambda s: None)
    client = InfoClient(transport, limiter=rl, sleep=lambda s: None)
    con = connect(str(tmp_path / "col.db"))
    col = Collector(con, client, limiter=rl, now_fn=lambda: now)

    res = col.collect_all(("BTC",), ("1h",), funding_days=1)
    assert res["candles_written"] == {"BTC:1h": 2}
    assert res["funding_written"] == {"BTC": 1}
    assert res["weight_used"] > 0


def test_gaps_detection_and_cli_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "g.db"
    t0 = 1_700_000_000_000 - (1_700_000_000_000 % HOUR_MS)
    # Missing bar at t0 + 2*HOUR_MS (1 missing bar)
    raw = [
        _raw_candle("BTC", "1h", t0),
        _raw_candle("BTC", "1h", t0 + HOUR_MS),
        _raw_candle("BTC", "1h", t0 + 3 * HOUR_MS),
    ]
    con = connect(str(db))
    backfill(con, InfoClient(lambda p: raw), "BTC", "1h", now_ms=t0 + 10 * HOUR_MS)
    rep = check_gaps(con, "BTC", "1h")
    assert rep.count == 3
    assert rep.gaps == ((t0 + HOUR_MS, t0 + 3 * HOUR_MS, 1),)
    con.close()

    rc = main(["gaps", "--db", str(db), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == EXIT_OK
    assert payload["total_gaps"] == 1
    assert payload["series"][0]["gaps"][0]["missing_bars"] == 1


def test_cli_collect_and_gaps_reject_bad_args(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["collect", "--coins", "DOGE", "--intervals", "1h", "--json"])
    assert rc == EXIT_USAGE
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "CONFIG_INVALID"

    rc = main(["collect", "--coins", "BTC", "--intervals", "2h", "--json"])
    assert rc == EXIT_USAGE
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "CONFIG_INVALID"

    rc = main(["gaps", "--db", str(tmp_path / "nope.db"), "--json"])
    assert rc == EXIT_RUNTIME
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "DB_MISSING"
