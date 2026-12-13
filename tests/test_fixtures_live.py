"""Parsers against REAL responses captured from mainnet /info (scripts/capture_fixtures.py).

Each fixture file is {"captured_at_ms", "request", "response"}; the response is untouched.
"""

import json
from pathlib import Path

import pytest

from sauh.hl_info import (
    HOUR_MS,
    InfoClient,
    ParseError,
    parse_candle,
    parse_funding,
    parse_margin_tables,
    parse_meta,
)

FIX = Path(__file__).parent / "fixtures"
TARGETS = ("BTC", "ETH", "SOL", "HYPE")


def load(prefix: str) -> dict:
    files = sorted(FIX.glob(f"{prefix}_20*.json"))
    assert files, f"missing fixture {prefix}"
    return json.loads(files[-1].read_text(encoding="utf-8"))


def test_candle_fixture_parses_and_is_hour_aligned():
    rec = load("candleSnapshot_BTC_1h_50")
    raw = rec["response"]
    candles = [parse_candle(r, "BTC", "1h") for r in raw]
    assert len(candles) == len(raw) >= 50
    for c in candles:
        assert c.t % HOUR_MS == 0
        assert c.close_t == c.t + HOUR_MS - 1  # observed: T is the last ms of the bar
    times = [c.t for c in candles]
    assert times == sorted(times) and len(set(times)) == len(times)


def test_candle_fixture_last_bar_was_still_forming():
    rec = load("candleSnapshot_BTC_1h_50")
    last = parse_candle(rec["response"][-1], "BTC", "1h")
    assert last.close_t > rec["captured_at_ms"]  # the API serves the open bar: never trade on it


def test_candle_raw_numeric_types_as_observed():
    raw = load("candleSnapshot_BTC_1h_50")["response"][0]
    assert set(raw) == {"t", "T", "s", "i", "o", "c", "h", "l", "v", "n"}
    assert all(isinstance(raw[k], str) for k in "ochlv")
    assert all(isinstance(raw[k], int) for k in ("t", "T", "n"))
    assert raw["s"] == "BTC" and raw["i"] == "1h"


def test_candle_rejects_wrong_coin_or_interval():
    raw = load("candleSnapshot_BTC_1h_50")["response"][0]
    with pytest.raises(ParseError):
        parse_candle(raw, "ETH", "1h")
    with pytest.raises(ParseError):
        parse_candle(raw, "BTC", "4h")


@pytest.mark.parametrize(
    "patch",
    [
        {"o": 46669.0},  # number where the API sends a string
        {"o": "nan"},
        {"o": "inf"},
        {"o": " 46669.0"},  # float() would strip whitespace; we do not
        {"t": "1796965200000"},  # int as string
        {"t": 1796965200000.0},  # float time
        {"n": True},
        {"v": "-1.0"},  # negative volume
    ],
)
def test_candle_rejects_coercible_garbage(patch):
    raw = dict(load("candleSnapshot_BTC_1h_50")["response"][0])
    raw.update(patch)
    with pytest.raises(ParseError):
        parse_candle(raw, "BTC", "1h")


def test_funding_fixture_parses():
    rec = load("fundingHistory_BTC_200h")
    raw = rec["response"]
    pts = [parse_funding(r) for r in raw]
    assert len(pts) == 200
    assert set(raw[0]) == {"coin", "fundingRate", "premium", "time"}
    assert isinstance(raw[0]["fundingRate"], str) and isinstance(raw[0]["time"], int)
    times = [p.time for p in pts]
    assert times == sorted(times)
    # Observed: funding times are hourly but carry millisecond jitter (not exact multiples).
    diffs = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert all(abs(d - HOUR_MS) < 1_000 for d in diffs)
    assert all(abs(p.rate) <= 0.005 for p in pts)  # documented cap: 4 percent per hour max


@pytest.mark.parametrize(
    "patch",
    [{"fundingRate": 0.0000125}, {"fundingRate": "nan"}, {"time": "1"}, {"coin": 1}],
)
def test_funding_rejects_coercible_garbage(patch):
    raw = dict(load("fundingHistory_BTC_200h")["response"][0])
    raw.update(patch)
    with pytest.raises(ParseError):
        parse_funding(raw)


def test_funding_client_rejects_rows_of_another_coin():
    rows = load("fundingHistory_BTC_200h")["response"]
    client = InfoClient(lambda p: rows, sleep=lambda s: None)
    with pytest.raises(ParseError):
        client.funding("ETH", 0)


def test_meta_fixture_targets():
    meta = parse_meta(load("meta")["response"])
    for coin in TARGETS:
        assert coin in meta
    got = {c: (meta[c].sz_decimals, meta[c].max_leverage) for c in TARGETS}
    # Values observed in the 2026-12-13 capture; a change here means re-check sizing tests.
    assert got == {"BTC": (5, 40), "ETH": (4, 25), "SOL": (2, 20), "HYPE": (2, 10)}
    assert all(not meta[c].only_isolated for c in TARGETS)


def test_meta_excludes_delisted_and_rejects_bad_types():
    raw = load("meta")["response"]
    delisted = {u["name"] for u in raw["universe"] if u.get("isDelisted")}
    assert delisted and not (delisted & set(parse_meta(raw)))
    bad = json.loads(json.dumps(raw))
    bad["universe"][0]["maxLeverage"] = "40"
    with pytest.raises(ParseError):
        parse_meta(bad)
    bad = json.loads(json.dumps(raw))
    bad["universe"][0]["isDelisted"] = "false"
    with pytest.raises(ParseError):
        parse_meta(bad)


def test_margin_tables_confirm_d8_tier0():
    raw = load("meta")["response"]
    tables = parse_margin_tables(raw)
    meta = parse_meta(raw)
    for coin in TARGETS:
        tiers = tables[meta[coin].margin_table_id]
        assert tiers[0] == (0.0, meta[coin].max_leverage)  # tier 0 starts at 0 notional
        assert tiers[1][0] >= 3_000_000  # next tier far beyond this project's notional
    # Docs: "For IDs less than 50, there is a single tier with max leverage equal to the ID."
    for m in meta.values():
        tiers = tables[m.margin_table_id]
        if m.margin_table_id < 50:
            assert tiers == [(0.0, m.margin_table_id)]
            assert m.max_leverage <= m.margin_table_id


def test_client_rejects_error_json_instead_of_list():
    client = InfoClient(lambda p: {"error": "boom"}, sleep=lambda s: None)
    with pytest.raises(ParseError):
        client.candles("BTC", "1h", 0, 1)
    with pytest.raises(ParseError):
        client.funding("BTC", 0)
    with pytest.raises(ParseError):
        InfoClient(lambda p: [], sleep=lambda s: None).meta()


def test_client_empty_candle_list_is_ok():
    assert InfoClient(lambda p: [], sleep=lambda s: None).candles("BTC", "1h", 0, 1) == []
