import numpy as np
import pytest

from sauh.backtest import BtConfig, run_backtest
from sauh.metrics import summarize
from sauh.strategies import donchian_breakout, rsi_reversion

from .helpers import make_bars, make_sig

CFG = BtConfig(equity0=1000, risk_pct=1.0, slippage_bps=0, max_leverage=3, exchange_max_leverage=20)


def test_reference_stop_loss_numbers():
    bars = make_bars([(100, 100, 100, 100), (100, 100, 97, 98), (98, 98, 98, 98)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG)
    t = res.trades[0]
    assert t.size == 5.0 and t.reason == "stop" and t.exit_px == 98.0
    assert t.pnl == pytest.approx(-10.4455) and t.r == pytest.approx(-1.04455)
    assert res.equity[-1] == pytest.approx(1000 - 10.4455)


def test_entry_is_next_open_not_signal_bar():
    bars = make_bars([(100, 100, 100, 100), (105, 106, 104, 105), (105, 106, 104, 105)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG)
    assert res.trades[0].entry_px == 105.0 and res.trades[0].entry_i == 1


def test_short_mirror():
    bars = make_bars([(100, 100, 100, 100), (100, 103, 100, 102), (102, 102, 102, 102)])
    res = run_backtest(bars, make_sig(3, {0: (-1, 2.0)}), CFG)
    t = res.trades[0]
    assert (
        t.reason == "stop" and t.exit_px == 102.0 and t.pnl == pytest.approx(-10.4545)
    )  # fee 0.00045*5*(100+102)


def test_stop_beats_tp_in_same_bar():
    bars = make_bars([(100, 100, 100, 100), (100, 110, 90, 100), (100, 100, 100, 100)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}, tp_r=2.0), CFG)
    assert res.trades[0].reason == "stop"


def test_take_profit_uses_maker_fee():
    bars = make_bars([(100, 100, 100, 100), (100, 105, 99.5, 104), (104, 104, 104, 104)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}, tp_r=2.0), CFG)
    t = res.trades[0]
    assert t.reason == "tp" and t.exit_px == 104.0
    assert t.fees == pytest.approx(0.00045 * 500 + 0.00015 * 5 * 104)
    assert t.r > 1.9


def test_gap_through_stop_fills_at_open():
    bars = make_bars(
        [(100, 100, 100, 100), (100, 101, 99.5, 100), (90, 91, 89, 90), (90, 90, 90, 90)]
    )
    res = run_backtest(bars, make_sig(4, {0: (1, 2.0)}), CFG)
    t = res.trades[0]
    assert t.reason == "stop_gap" and t.exit_px == 90.0 and t.r < -4  # worse than -1R


def test_funding_long_pays_short_receives():
    f = [0, 0.001, 0]
    bars = make_bars(
        [(100, 100, 100, 100), (100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100)], funding=f
    )
    long = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG).trades[0]
    short = run_backtest(bars, make_sig(3, {0: (-1, 2.0)}), CFG).trades[0]
    assert long.funding == pytest.approx(0.5) and short.funding == pytest.approx(-0.5)


def test_time_stop_and_signal_exit():
    rows = [(100, 100.2, 99.8, 100)] * 8
    bars = make_bars(rows)
    t = run_backtest(bars, make_sig(8, {0: (1, 2.0)}, max_hold=3), CFG).trades[0]
    assert t.reason == "time" and t.exit_i - t.entry_i == 3
    t2 = run_backtest(bars, make_sig(8, {0: (1, 2.0)}, exits_long=[2]), CFG).trades[0]
    assert t2.reason == "signal" and t2.exit_i == 3


def test_open_position_closed_at_end():
    bars = make_bars([(100, 100, 100, 100), (100, 101, 99.5, 100.5), (100.5, 101, 100, 100.6)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG)
    assert res.trades[0].reason == "eof"


def test_rejections_counted():
    cfg = BtConfig(equity0=200, risk_pct=1.0, min_notional=10_000, slippage_bps=0)
    bars = make_bars([(100, 100, 100, 100), (100, 101, 99, 100), (100, 100, 100, 100)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), cfg)
    assert not res.trades and res.rejected == {"below_min_notional": 1}


def test_stop_beyond_liquidation_rejected():
    cfg = BtConfig(
        equity0=1000, risk_pct=1.0, slippage_bps=0, max_leverage=5, exchange_max_leverage=5
    )
    # long liq at 5x, mmr 10%: 100*0.8/0.9 = 88.9 ; a 20-wide stop (80) is beyond it
    bars = make_bars([(100, 100, 100, 100), (100, 101, 99, 100), (100, 100, 100, 100)])
    res = run_backtest(bars, make_sig(3, {0: (1, 20.0)}), cfg)
    assert res.rejected.get("stop_beyond_liq") == 1 and not res.trades


def test_equity_conservation_property():
    rng = np.random.default_rng(3)
    for seed in range(5):
        rng = np.random.default_rng(seed)
        n = 400
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
        o = np.concatenate([[100], c[:-1]]) * (1 + rng.normal(0, 0.001, n))
        h = np.maximum(o, c) * (1 + rng.uniform(0, 0.005, n))
        l = np.minimum(o, c) * (1 - rng.uniform(0, 0.005, n))
        f = rng.normal(0, 1e-5, n)
        bars = make_bars(list(zip(o, h, l, c, strict=True)), funding=f)
        for sig in (donchian_breakout(bars, 10, 5), rsi_reversion(bars, trend_n=20)):
            cfg = BtConfig(equity0=200)
            res = run_backtest(bars, sig, cfg)
            assert res.equity[-1] == pytest.approx(200 + sum(t.pnl for t in res.trades), abs=1e-6)
            assert all(t.exit_i >= t.entry_i for t in res.trades)
            for a, b in zip(res.trades, res.trades[1:], strict=False):
                assert b.entry_i >= a.exit_i  # one position at a time


def test_no_lookahead_signals():
    rng = np.random.default_rng(11)
    n = 300
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    bars = make_bars(list(zip(c, c * 1.003, c * 0.997, c, strict=True)))
    for fn in (lambda b: donchian_breakout(b, 10, 5), lambda b: rsi_reversion(b, trend_n=30)):
        full = fn(bars)
        for k in (120, 200, 250):
            part = fn(bars.slice(0, k))
            assert (full.side[:k] == part.side).all()
            assert np.allclose(full.stop_dist[:k], part.stop_dist)
            assert (full.exit_long[:k] == part.exit_long).all()


def test_summary_runs_and_is_consistent():
    bars = make_bars([(100, 100, 100, 100), (100, 100, 97, 98), (98, 98, 98, 98)])
    res = run_backtest(bars, make_sig(3, {0: (1, 2.0)}), CFG)
    s = summarize(res, 1000)
    assert s.trades == 1 and s.win_rate == 0.0 and s.total_return_pct == pytest.approx(-1.04455)
    assert s.losing_streak == 1 and s.max_drawdown_pct > 0
