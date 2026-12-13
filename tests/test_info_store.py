import sqlite3

import pytest

from sauh.hl_info import (
    InfoClient,
    ParseError,
    RateLimiter,
    parse_candle,
    parse_funding,
    parse_meta,
)
from sauh.store import (
    connect,
    find_gaps,
    latest_time,
    load_candles,
    load_funding,
    upsert_candles,
    upsert_funding,
)

RAW = {
    "T": 1700003599999,
    "c": "100.5",
    "h": "101",
    "i": "1h",
    "l": "99",
    "n": 12,
    "o": "100",
    "s": "BTC",
    "t": 1700000000000,
    "v": "3.5",
}


def test_parse_candle_real_shape():
    c = parse_candle(RAW, "BTC", "1h")
    assert (c.open, c.high, c.low, c.close, c.volume, c.trades) == (
        100.0,
        101.0,
        99.0,
        100.5,
        3.5,
        12,
    )


def test_parse_candle_rejects():
    for patch in ({"h": "99.5"}, {"o": "abc"}, {"T": 1}):
        with pytest.raises(ParseError):
            parse_candle({**RAW, **patch}, "BTC", "1h")
    bad = dict(RAW)
    del bad["c"]
    with pytest.raises(ParseError):
        parse_candle(bad, "BTC", "1h")


def test_parse_funding_and_meta():
    f = parse_funding({"coin": "ETH", "fundingRate": "0.0000125", "premium": "0.0001", "time": 5})
    assert f.rate == 1.25e-5 and f.time == 5
    with pytest.raises(ParseError):
        parse_funding({"coin": "ETH"})
    m = parse_meta(
        {
            "universe": [
                {"name": "BTC", "szDecimals": 5, "maxLeverage": 40},
                {"name": "OLD", "szDecimals": 1, "maxLeverage": 3, "isDelisted": True},
            ]
        }
    )
    assert set(m) == {"BTC"} and m["BTC"].sz_decimals == 5


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def time(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def test_rate_limiter_waits_exactly_what_is_needed():
    ck = FakeClock()
    rl = RateLimiter(60, clock=ck.time, sleep=ck.sleep)  # 1 weight/s, capacity 60
    assert rl.acquire(60) == 0.0
    assert rl.acquire(10) == pytest.approx(10.0)
    assert ck.slept == [pytest.approx(10.0)]
    ck.now += 1000
    assert rl.acquire(60) == 0.0  # refilled, capped at capacity


def test_rate_limiter_rejects_oversize():
    with pytest.raises(ValueError):
        RateLimiter(10).acquire(11)


def test_funding_pagination_unknown_page_size():
    rows = [
        {"coin": "BTC", "fundingRate": "0.00001", "premium": "0", "time": 1000 + i}
        for i in range(25)
    ]
    calls = []

    def transport(payload):
        calls.append(payload["startTime"])
        return [r for r in rows if r["time"] >= payload["startTime"]][:10]  # server caps at 10

    pts = InfoClient(transport, sleep=lambda s: None).funding("BTC", 1000)
    assert [p.time for p in pts] == list(range(1000, 1025))
    assert len(calls) == 4 and calls[1] == 1010


def test_funding_stops_when_server_does_not_advance():
    row = {"coin": "BTC", "fundingRate": "0", "premium": "0", "time": 500}
    n = []

    def transport(payload):
        n.append(1)
        return [row]

    pts = InfoClient(transport, sleep=lambda s: None).funding("BTC", 500)
    assert len(pts) == 1 and len(n) <= 3


def test_client_retries_then_raises():
    attempts = []

    def transport(payload):
        attempts.append(1)
        raise OSError("boom")

    c = InfoClient(transport, retries=2, sleep=lambda s: None)
    with pytest.raises(RuntimeError):
        c.meta()
    assert len(attempts) == 3


def test_client_charges_limiter_for_rows():
    ck = FakeClock()
    rl = RateLimiter(1200, clock=ck.time, sleep=ck.sleep)
    raws = [
        {**RAW, "t": 1700000000000 + i * 3_600_000, "T": 1700000000000 + i * 3_600_000 + 1}
        for i in range(120)
    ]
    InfoClient(lambda p: raws, rl).candles("BTC", "1h", 0, 1)
    assert rl.tokens == pytest.approx(1200 - 20 - 2)


def test_store_idempotent_upsert_and_overwrite(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    c = parse_candle(RAW, "BTC", "1h")
    assert upsert_candles(con, [c]) == 1
    upsert_candles(con, [c, c])
    assert len(load_candles(con, "BTC", "1h")) == 1
    final = parse_candle({**RAW, "c": "100.9", "h": "101.5"}, "BTC", "1h")
    upsert_candles(con, [final])
    got = load_candles(con, "BTC", "1h")
    assert len(got) == 1 and got[0].close == 100.9


def test_store_funding_and_latest_and_gaps(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    pts = [
        parse_funding({"coin": "BTC", "fundingRate": "0.1", "premium": "0", "time": t})
        for t in (1, 2, 5)
    ]
    upsert_funding(con, pts)
    upsert_funding(con, pts)
    assert [p.time for p in load_funding(con, "BTC")] == [1, 2, 5]
    assert find_gaps([1, 2, 5], 1) == [(2, 5)]
    assert latest_time(con, "BTC", "1h") is None
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_store_rejects_null(tmp_path):
    con = connect(str(tmp_path / "t.db"))
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO funding VALUES ('BTC', 1, NULL, 0)")
