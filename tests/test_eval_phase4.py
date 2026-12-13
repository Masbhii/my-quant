"""Phase 4 tests: verdict rule, statistics edge cases, cost sensitivity, regime split,
coin-flip baseline determinism, and CLI backtest/walkforward/results.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from sauh.backtest import BtConfig, Trade
from sauh.cli import EXIT_OK, EXIT_USAGE, main
from sauh.hl_info import HOUR_MS
from sauh.metrics import Summary, evaluate_verdict, summarize_trades
from sauh.store import connect, upsert_candles
from sauh.types import Candle
from sauh.walkforward import (
    coin_flip_baseline,
    evaluate_strategy,
    make_folds,
    realized_volatility,
    render_results_markdown,
)

from .helpers import make_bars


def _synthetic_bars(n: int = 800, seed: int = 19):
    rng = np.random.default_rng(seed)
    c = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.012, n)))
    o = np.concatenate([[100.0], c[:-1]]) * (1.0 + rng.normal(0.0, 0.001, n))
    h = np.maximum(o, c) * (1.0 + rng.uniform(0.0, 0.006, n))
    lo = np.minimum(o, c) * (1.0 - rng.uniform(0.0, 0.006, n))
    return make_bars(list(zip(o, h, lo, c, strict=True)))


def _make_summary(
    trades: int = 50, exp: float = 0.30, ci_lo: float = 0.05, t: float = 2.5
) -> Summary:
    return Summary(
        trades=trades,
        win_rate=0.5,
        win_rate_ci=(0.35, 0.65),
        expectancy_r=exp,
        expectancy_ci=(ci_lo, exp + 0.25),
        t_stat=t,
        profit_factor=1.5,
        max_drawdown_pct=5.0,
        total_return_pct=10.0,
        exposure_pct=25.0,
        fees_usd=1.0,
        funding_usd=0.0,
        losing_streak=3,
    )


def test_verdict_rule_is_mechanical() -> None:
    good = _make_summary(trades=50, exp=0.30, ci_lo=0.05, t=2.5)
    assert evaluate_verdict(good, expectancy_at_5bps=0.10, coin_flip_p95=0.15) == "edge supported"
    # Failing any single gate flips verdict to "not supported"
    assert evaluate_verdict(_make_summary(trades=0), 0.10, 0.15) == "not supported"
    assert evaluate_verdict(_make_summary(ci_lo=0.0), 0.10, 0.15) == "not supported"
    assert evaluate_verdict(_make_summary(t=2.0), 0.10, 0.15) == "not supported"
    assert evaluate_verdict(good, expectancy_at_5bps=0.0, coin_flip_p95=0.15) == "not supported"
    assert evaluate_verdict(good, expectancy_at_5bps=0.10, coin_flip_p95=0.30) == "not supported"


def test_summarize_trades_edge_cases() -> None:
    """Appendix E: n=0, n=1, all wins, all losses never crash or divide by zero."""
    s0 = summarize_trades([], 200.0, total_bars=100)
    assert s0.trades == 0 and s0.win_rate == 0.0 and s0.profit_factor == 0.0 and s0.t_stat == 0.0

    win = Trade(1, 0, 2, 100.0, 104.0, 1.0, 2.0, 0.1, 0.0, 3.9, 1.95, "tp")
    loss = Trade(1, 3, 5, 100.0, 98.0, 1.0, 2.0, 0.1, 0.0, -2.1, -1.05, "stop")

    s1 = summarize_trades([win], 200.0, total_bars=100)
    assert s1.trades == 1 and math.isinf(s1.profit_factor) and s1.t_stat == 0.0

    sl = summarize_trades([loss, loss], 200.0, total_bars=100)
    assert sl.trades == 2 and sl.profit_factor == 0.0 and sl.losing_streak == 2


def test_realized_volatility_is_strictly_causal() -> None:
    bars = _synthetic_bars(200, seed=5)
    full = realized_volatility(bars.c, window=24)
    part = realized_volatility(bars.c[:120], window=24)
    assert np.allclose(full[:120], part, equal_nan=True)


def test_coin_flip_baseline_is_deterministic() -> None:
    bars = _synthetic_bars(600, seed=11)
    folds = make_folds(len(bars), train=200, test=100, embargo=48)
    cfg = BtConfig(equity0=200.0, sz_decimals=2, exchange_max_leverage=20)
    b1 = coin_flip_baseline(bars, "donchian", folds, cfg, oos_trades_count=20, n_reps=30, seed=7)
    b2 = coin_flip_baseline(bars, "donchian", folds, cfg, oos_trades_count=20, n_reps=30, seed=7)
    assert b1 == b2


def test_evaluate_strategy_embargo_guard_and_reproducibility() -> None:
    bars = _synthetic_bars(700, seed=3)
    cfg = BtConfig(equity0=200.0, sz_decimals=2, exchange_max_leverage=20)

    # Embargo smaller than max_hold (48) must be rejected
    with pytest.raises(ValueError, match="embargo"):
        evaluate_strategy(bars, "SOL", "rsi_reversion", "1h", cfg, train=200, test=100, embargo=10)

    r1 = evaluate_strategy(
        bars, "SOL", "donchian", "1h", cfg, train=250, test=150, embargo=48, min_trades=2, n_reps=20
    )
    r2 = evaluate_strategy(
        bars, "SOL", "donchian", "1h", cfg, train=250, test=150, embargo=48, min_trades=2, n_reps=20
    )
    assert r1.oos_summary == r2.oos_summary
    assert r1.regimes.trending.trades + r1.regimes.ranging.trades == r1.oos_summary.trades
    assert render_results_markdown([r1], "1h", 250, 150, 48, 7) == render_results_markdown(
        [r2], "1h", 250, 150, 48, 7
    )


def test_cli_backtest_and_walkforward(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "bt.db"
    bars = _synthetic_bars(500, seed=21)
    t0 = 1_700_000_000_000
    candles = [
        Candle(
            "SOL",
            "1h",
            t0 + i * HOUR_MS,
            t0 + (i + 1) * HOUR_MS - 1,
            float(bars.o[i]),
            float(bars.h[i]),
            float(bars.l[i]),
            float(bars.c[i]),
            100.0,
            10,
        )
        for i in range(len(bars))
    ]
    con = connect(str(db))
    upsert_candles(con, candles)
    con.close()

    rc = main(
        [
            "backtest",
            "--strategy",
            "donchian",
            "--coin",
            "SOL",
            "--interval",
            "1h",
            "--params",
            "entry_n=15,exit_n=5",
            "--db",
            str(db),
            "--json",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == EXIT_OK and out["ok"] is True and out["bars"] == 500
    assert "win_rate_ci" in out["summary"] and "expectancy_ci" in out["summary"]

    # Bad parameter rejected with exit code 2
    rc = main(
        [
            "backtest",
            "--strategy",
            "donchian",
            "--coin",
            "SOL",
            "--params",
            "unknown_key=5",
            "--db",
            str(db),
            "--json",
        ]
    )
    assert rc == EXIT_USAGE
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "CONFIG_INVALID"

    # Walk-forward embargo < 48 rejected with exit code 2
    rc = main(
        [
            "walkforward",
            "--strategy",
            "rsi_reversion",
            "--coin",
            "SOL",
            "--train",
            "200",
            "--test",
            "100",
            "--embargo",
            "10",
            "--db",
            str(db),
            "--json",
        ]
    )
    assert rc == EXIT_USAGE
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "CONFIG_INVALID"
