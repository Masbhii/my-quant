"""Phase 3 engine verification tests: bars_from_db, real-fixture scenarios, equity cross-check,
price scale invariance, and Appendix E edge cases.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from sauh.backtest import BtConfig, bars_from_candles, bars_from_db, run_backtest
from sauh.hl_info import HOUR_MS, parse_candle, parse_funding
from sauh.rules import floor_size
from sauh.store import connect, upsert_candles, upsert_funding
from sauh.strategies import Bars, donchian_breakout, rsi_reversion
from sauh.types import Candle, FundingPoint

from .helpers import make_bars, make_sig

FIX = Path(__file__).parent / "fixtures"
REPO_DB = Path(__file__).resolve().parent.parent / "data" / "sauh.db"


def _load_fixture_bars() -> Bars:
    c_rec = json.loads(
        sorted(FIX.glob("candleSnapshot_BTC_1h_50_20*.json"))[-1].read_text(encoding="utf-8")
    )
    f_rec = json.loads(
        sorted(FIX.glob("fundingHistory_BTC_200h_20*.json"))[-1].read_text(encoding="utf-8")
    )
    now = c_rec["captured_at_ms"]
    candles = [
        c for c in (parse_candle(r, "BTC", "1h") for r in c_rec["response"]) if c.close_t < now
    ]
    funding = [parse_funding(r) for r in f_rec["response"]]
    return bars_from_candles(candles, funding)


def _independent_equity_from_trades(
    bars: Bars, trades: list, equity0: float, taker_fee: float
) -> np.ndarray:
    """Recompute bar-by-bar equity independently of the engine's internal cash loop."""
    n = len(bars)
    eq = np.empty(n, dtype=np.float64)
    realized = equity0
    by_entry = {t.entry_i: t for t in trades}
    by_exit = {t.exit_i: t for t in trades}
    active = None
    cum_funding = 0.0

    for i in range(n):
        if active is not None and active.exit_i == i and active.reason == "signal":
            realized += active.pnl
            active = None
            cum_funding = 0.0

        if i in by_entry:
            active = by_entry[i]
            cum_funding = 0.0

        if active is not None:
            cum_funding += active.side * active.size * bars.o[i] * bars.funding[i]

        if active is not None and i in by_exit and by_exit[i] is active:
            realized += active.pnl
            active = None
            cum_funding = 0.0

        if active is None:
            eq[i] = realized
        else:
            entry_fee = taker_fee * active.size * active.entry_px
            mtm = active.side * active.size * (bars.c[i] - active.entry_px)
            eq[i] = realized - entry_fee - cum_funding + mtm
    return eq


def test_bars_from_db_hand_computed_funding_alignment(tmp_path: Path) -> None:
    """Hand-computed funding alignment across 4h bars, boundaries, jitter, and out-of-range pts."""
    step = 4 * HOUR_MS
    t0 = 1_700_000_000_000 - (1_700_000_000_000 % step)
    candles = [
        Candle("BTC", "4h", t0, t0 + step - 1, 100.0, 105.0, 99.0, 102.0, 10.0, 5),
        Candle("BTC", "4h", t0 + step, t0 + 2 * step - 1, 102.0, 106.0, 101.0, 104.0, 12.0, 6),
        Candle("BTC", "4h", t0 + 2 * step, t0 + 3 * step - 1, 104.0, 107.0, 103.0, 105.0, 8.0, 4),
    ]
    funding = [
        FundingPoint("BTC", t0 - 1, 0.999, 0.0),  # before bar 0 -> ignored
        FundingPoint("BTC", t0, 0.0001, 0.0),  # exact open of bar 0
        FundingPoint("BTC", t0 + HOUR_MS + 22, 0.0002, 0.0),  # inside bar 0 with jitter
        FundingPoint("BTC", t0 + step - 1, 0.0003, 0.0),  # exact close_t of bar 0
        # bar 1 has 2 funding points (one negative)
        FundingPoint("BTC", t0 + step + 50, -0.0001, 0.0),
        FundingPoint("BTC", t0 + step + 2 * HOUR_MS, 0.0004, 0.0),
        # bar 2 has NO funding points -> 0.0
        FundingPoint("BTC", t0 + 3 * step, 0.888, 0.0),  # after bar 2 -> ignored
    ]
    con = connect(str(tmp_path / "align.db"))
    upsert_candles(con, candles)
    upsert_funding(con, funding)

    bars = bars_from_db(con, "BTC", "4h")
    assert len(bars) == 3
    assert list(bars.o) == [100.0, 102.0, 104.0]
    assert bars.funding[0] == pytest.approx(0.0001 + 0.0002 + 0.0003, abs=1e-12)
    assert bars.funding[1] == pytest.approx(-0.0001 + 0.0004, abs=1e-12)
    assert bars.funding[2] == pytest.approx(0.0, abs=1e-12)

    # Empty coin returns length-0 Bars
    empty = bars_from_db(con, "SOL", "4h")
    assert len(empty) == 0
    con.close()


def test_real_fixture_hand_verifiable_scenario() -> None:
    """Hand-verify one complete trade on real captured BTC 1h fixture bars + funding."""
    bars = _load_fixture_bars()
    assert len(bars) >= 50
    # Enter long on bar 0 signal -> fills at bar 1 open; signal exit on bar 3 -> exits bar 4 open.
    # Use wide stop (5000 USD) so no intraday stop is hit on bars 1..3.
    stop_dist = 5000.0
    cfg = BtConfig(
        equity0=1000.0,
        risk_pct=1.0,
        taker_fee=0.00045,
        maker_fee=0.00015,
        slippage_bps=0.0,
        max_leverage=3.0,
        exchange_max_leverage=40,
        sz_decimals=5,
        min_notional=10.0,
    )
    sig = make_sig(len(bars), entries={0: (1, stop_dist)}, exits_long=[3])
    res = run_backtest(bars, sig, cfg)
    assert len(res.trades) == 1
    t = res.trades[0]

    entry_px = float(bars.o[1])
    exit_px = float(bars.o[4])
    expected_size = floor_size(10.0 / stop_dist, 5)
    expected_risk = expected_size * stop_dist
    expected_funding = sum(
        expected_size * float(bars.o[i]) * float(bars.funding[i]) for i in (1, 2, 3)
    )
    expected_fees = 0.00045 * expected_size * (entry_px + exit_px)
    expected_pnl = expected_size * (exit_px - entry_px) - expected_fees - expected_funding

    assert t.reason == "signal"
    assert (t.entry_i, t.exit_i) == (1, 4)
    assert t.size == pytest.approx(expected_size, abs=1e-12)
    assert t.funding == pytest.approx(expected_funding, abs=1e-9)
    assert t.fees == pytest.approx(expected_fees, abs=1e-9)
    assert t.pnl == pytest.approx(expected_pnl, abs=1e-9)
    assert t.r == pytest.approx(expected_pnl / expected_risk, abs=1e-9)
    assert res.equity[-1] == pytest.approx(1000.0 + expected_pnl, abs=1e-9)


def test_independent_equity_crosscheck_on_real_fixture() -> None:
    """Recompute bar-by-bar equity from trade list and compare to engine equity to 1e-6."""
    bars = _load_fixture_bars()
    cfg = BtConfig(equity0=200.0, sz_decimals=5, exchange_max_leverage=40)
    for sig in (
        donchian_breakout(bars, entry_n=5, exit_n=3, atr_n=5),
        rsi_reversion(bars, rsi_n=5, trend_n=10, atr_n=5, max_hold=8),
    ):
        res = run_backtest(bars, sig, cfg)
        recomputed = _independent_equity_from_trades(bars, res.trades, cfg.equity0, cfg.taker_fee)
        assert np.allclose(recomputed, res.equity, atol=1e-6)
        assert res.equity[-1] == pytest.approx(
            cfg.equity0 + sum(t.pnl for t in res.trades), abs=1e-6
        )


def test_independent_equity_crosscheck_on_collected_db() -> None:
    """If data/sauh.db exists locally, cross-check all 4 coins x 1h on full 5,000-bar history."""
    if not REPO_DB.exists():
        pytest.skip("data/sauh.db not present in clean CI checkout")
    con = connect(str(REPO_DB))
    try:
        meta = {"BTC": (5, 40), "ETH": (4, 25), "SOL": (2, 20), "HYPE": (2, 10)}
        for coin, (sz_dec, max_lev) in meta.items():
            bars = bars_from_db(con, coin, "1h")
            if len(bars) == 0:
                continue
            cfg = BtConfig(equity0=200.0, sz_decimals=sz_dec, exchange_max_leverage=max_lev)
            for sig in (donchian_breakout(bars), rsi_reversion(bars)):
                res = run_backtest(bars, sig, cfg)
                recomputed = _independent_equity_from_trades(
                    bars, res.trades, cfg.equity0, cfg.taker_fee
                )
                assert np.allclose(recomputed, res.equity, atol=1e-6)
                assert res.equity[-1] == pytest.approx(
                    cfg.equity0 + sum(t.pnl for t in res.trades), abs=1e-6
                )
    finally:
        con.close()


def test_price_scale_invariance_property() -> None:
    """Scaling prices by a constant factor scales PnL linearly (jointly with equity) and keeps
    R-multiples identical (both at fixed equity with fine lot size and at scaled equity).
    """
    rng = np.random.default_rng(42)
    n = 600
    c = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.012, n)))
    o = np.concatenate([[100.0], c[:-1]]) * (1 + rng.normal(0, 0.001, n))
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.006, n))
    lo = np.minimum(o, c) * (1 - rng.uniform(0, 0.006, n))
    f = rng.normal(0, 1e-5, n)
    base = make_bars(list(zip(o, h, lo, c, strict=True)), funding=f)

    def scale_bars(b: Bars, k: float) -> Bars:
        return Bars(b.t, b.o * k, b.h * k, b.l * k, b.c * k, b.funding)

    for strat in (
        lambda b: donchian_breakout(b, 10, 5),
        lambda b: rsi_reversion(b, rsi_n=5, oversold=35.0, overbought=65.0, trend_n=50),
    ):
        # 1. Joint price + equity + min_notional scaling (realistic sz_decimals=2):
        #    size is identical, PnL / fees / funding / equity scale linearly by k, R identical.
        cfg_base = BtConfig(equity0=200.0, sz_decimals=2, min_notional=10.0)
        r0 = run_backtest(base, strat(base), cfg_base)
        assert len(r0.trades) >= 5
        for k in (0.5, 10.0, 100.0):
            sb = scale_bars(base, k)
            cfg_k = BtConfig(equity0=200.0 * k, sz_decimals=2, min_notional=10.0 * k)
            rk = run_backtest(sb, strat(sb), cfg_k)
            assert len(rk.trades) == len(r0.trades)
            assert np.allclose(rk.equity, r0.equity * k, rtol=1e-9, atol=1e-7)
            for t0, tk in zip(r0.trades, rk.trades, strict=True):
                assert (tk.entry_i, tk.exit_i, tk.reason) == (t0.entry_i, t0.exit_i, t0.reason)
                assert tk.size == pytest.approx(t0.size, rel=1e-9)
                assert tk.pnl == pytest.approx(t0.pnl * k, rel=1e-9, abs=1e-8)
                assert tk.r == pytest.approx(t0.r, rel=1e-9, abs=1e-9)

        # 2. Fixed-equity price scaling (high sz_decimals so lot rounding does not quantize):
        #    risk-based sizing scales size by 1/k, so dollar PnL and R-multiples are identical.
        cfg_fine = BtConfig(equity0=200.0, sz_decimals=10, min_notional=10.0)
        rf0 = run_backtest(base, strat(base), cfg_fine)
        for k in (0.1, 10.0, 37.5):
            sb = scale_bars(base, k)
            rfk = run_backtest(sb, strat(sb), cfg_fine)
            assert len(rfk.trades) == len(rf0.trades)
            for t0, tk in zip(rf0.trades, rfk.trades, strict=True):
                assert tk.size == pytest.approx(t0.size / k, rel=1e-7)
                assert tk.pnl == pytest.approx(t0.pnl, rel=1e-7, abs=1e-7)
                assert tk.r == pytest.approx(t0.r, rel=1e-7, abs=1e-7)


def test_appendix_e_engine_edge_cases() -> None:
    """Entry on last bar skipped; funding while flat not charged; warm-up NaNs produce no signal."""
    cfg = BtConfig(equity0=1000.0, slippage_bps=0.0)

    # 1. Signal on the last bar has no next open -> skipped, equity unchanged
    bars = make_bars([(100, 101, 99, 100)] * 4, funding=[0.01, 0.01, 0.01, 0.01])
    res = run_backtest(bars, make_sig(4, entries={3: (1, 2.0)}), cfg)
    assert not res.trades
    assert np.all(res.equity == 1000.0)  # also proves funding while flat is never charged

    # 2. Warm-up NaNs in indicators never produce a signal
    short_bars = make_bars(
        [(100 + i * 0.5, 101 + i * 0.5, 99 + i * 0.5, 100.5 + i * 0.5) for i in range(15)]
    )
    assert np.all(donchian_breakout(short_bars, entry_n=20, exit_n=10, atr_n=14).side == 0)
    assert np.all(rsi_reversion(short_bars, rsi_n=14, trend_n=200, atr_n=14).side == 0)
