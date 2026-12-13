"""Unit and property tests for sauh/xs_backtest.py: equity conservation, turnover-only fee math,
funding sign, no-lookahead prefix truncation, and random-pair baseline determinism.
"""

from __future__ import annotations

import numpy as np
import pytest

from sauh.hl_info import HOUR_MS
from sauh.xs_backtest import (
    XsConfig,
    align_bars,
    compute_xs_targets,
    random_pair_baseline,
    run_xs_backtest,
)

from .helpers import make_bars


def _make_panel(n: int = 300, seed: int = 13):
    rng = np.random.default_rng(seed)
    step = 4 * HOUR_MS
    # Start on a Monday 00:00 UTC (2025-01-06 00:00 UTC = 1736121600000)
    t0 = 1_736_121_600_000
    coins = ("BTC", "ETH", "SOL", "HYPE")
    bars_map = {}
    for ci, coin in enumerate(coins):
        c = (100.0 * (ci + 1)) * np.exp(np.cumsum(rng.normal(0.0, 0.015, n)))
        o = np.concatenate([[100.0 * (ci + 1)], c[:-1]])
        h = np.maximum(o, c) * 1.005
        lo = np.minimum(o, c) * 0.995
        f = rng.normal(0.00005, 0.00002, n)
        bars_map[coin] = make_bars(list(zip(o, h, lo, c, strict=True)), funding=f, t0=t0, step=step)
    return align_bars(bars_map, coins)


def test_xs_equity_conservation_exact() -> None:
    """equity[-1] - equity0 == gross_pnl - total_fees - total_slippage - total_funding."""
    panel = _make_panel(400, seed=5)
    cfg = XsConfig(equity0=200.0, gross_leverage=1.0, fee_rate=0.00045, slippage_bps=2.0)
    for direction in (1, -1):
        w = compute_xs_targets(panel, lookback_bars=42, direction=direction)
        res = run_xs_backtest(panel, w, cfg)
        assert res.rebalances >= 5
        net = res.gross_pnl - res.total_fees - res.total_slippage - res.total_funding
        assert (res.equity[-1] - cfg.equity0) == pytest.approx(net, abs=1e-9)


def test_xs_zero_turnover_when_same_positions_held() -> None:
    """If target sizes stay identical across a second rebalance, zero extra fee/slippage is paid."""
    t0 = 1_736_121_600_000
    step = 4 * HOUR_MS
    b_a = make_bars([(100, 100, 100, 100)] * 10, t0=t0, step=step)
    b_b = make_bars([(100, 100, 100, 100)] * 10, t0=t0, step=step)
    panel = align_bars({"A": b_a, "B": b_b}, ("A", "B"))

    w = np.full((2, 10), np.nan)
    w[:, 1] = [0.5, -0.5]  # open 1.0 A long, 1.0 B short ($100 each)
    w[:, 5] = [0.5, -0.5]  # unchanged prices -> near-zero delta
    cfg = XsConfig(
        equity0=250.0,
        gross_leverage=1.0,
        fee_rate=0.001,
        slippage_bps=0.0,
        sz_decimals=(0, 0),  # floor_size(1.25, 0) == 1.0 both before and after $0.20 fee
    )
    res = run_xs_backtest(panel, w, cfg)
    # Only initial entry of 1 A + 1 B ($200 turnover -> $0.20 fee); second rebalance trades 0!
    assert res.total_turnover_usd == pytest.approx(200.0, abs=1e-9)
    assert res.total_fees == pytest.approx(0.20, abs=1e-9)


def test_xs_funding_sign_long_pays_short_receives() -> None:
    t0 = 1_736_121_600_000
    step = 4 * HOUR_MS
    # Coin A has +0.01 funding on bar 1; Coin B has 0 funding -> Long A pays $1.00
    b_a = make_bars([(100, 100, 100, 100)] * 4, funding=[0.0, 0.01, 0.0, 0.0], t0=t0, step=step)
    b_b = make_bars([(100, 100, 100, 100)] * 4, funding=[0.0, 0.0, 0.0, 0.0], t0=t0, step=step)
    panel = align_bars({"A": b_a, "B": b_b}, ("A", "B"))
    w = np.full((2, 4), np.nan)
    w[:, 1] = [0.5, -0.5]
    cfg = XsConfig(equity0=200.0, fee_rate=0.0, slippage_bps=0.0, sz_decimals=(2, 2))
    res = run_xs_backtest(panel, w, cfg)
    assert res.total_funding == pytest.approx(1.0, abs=1e-9)
    assert res.equity[-1] == pytest.approx(199.0, abs=1e-9)


def test_xs_targets_no_lookahead_by_prefix_truncation() -> None:
    panel = _make_panel(300, seed=9)
    full = compute_xs_targets(panel, lookback_bars=42, direction=1)
    for k in (100, 180, 250):
        part = compute_xs_targets(panel.slice(0, k), lookback_bars=42, direction=1)
        assert np.allclose(full[:, :k], part, equal_nan=True)


def test_random_pair_baseline_deterministic() -> None:
    panel = _make_panel(250, seed=3)
    cfg = XsConfig(equity0=200.0)
    b1 = random_pair_baseline(panel, 42, cfg, n_reps=25, seed=7)
    b2 = random_pair_baseline(panel, 42, cfg, n_reps=25, seed=7)
    assert b1 == b2


def test_xs_top_k_basket_weights_and_conservation() -> None:
    """Top-3 / Bottom-3 on a 12-coin panel keeps +0.5 long / -0.5 short and conserves equity."""
    rng = np.random.default_rng(29)
    step = 4 * HOUR_MS
    t0 = 1_736_121_600_000
    coins = tuple(f"C{i}" for i in range(12))
    bars_map = {}
    for ci, coin in enumerate(coins):
        c = (50.0 + 10.0 * ci) * np.exp(np.cumsum(rng.normal(0.0, 0.015, 220)))
        o = np.concatenate([[50.0 + 10.0 * ci], c[:-1]])
        bars_map[coin] = make_bars(
            list(zip(o, np.maximum(o, c) * 1.005, np.minimum(o, c) * 0.995, c, strict=True)),
            t0=t0,
            step=step,
        )
    panel = align_bars(bars_map, coins)
    w = compute_xs_targets(panel, lookback_bars=42, direction=1, top_k=3)
    valid_cols = np.where(~np.isnan(w[0]))[0]
    assert len(valid_cols) >= 3
    for col in valid_cols:
        assert int((w[:, col] > 0).sum()) == 3
        assert int((w[:, col] < 0).sum()) == 3
        assert float(w[w[:, col] > 0, col].sum()) == pytest.approx(0.5)
        assert float(w[w[:, col] < 0, col].sum()) == pytest.approx(-0.5)

    cfg = XsConfig(equity0=200.0, sz_decimals=(2,) * 12)
    res = run_xs_backtest(panel, w, cfg)
    net = res.gross_pnl - res.total_fees - res.total_slippage - res.total_funding
    assert (res.equity[-1] - cfg.equity0) == pytest.approx(net, abs=1e-9)
