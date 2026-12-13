"""Tests for scripts/diag_step0.py: read-only DB enforcement, exact cost decomposition identity,
distribution stats, sanity-gate failure detection, and block-bootstrap determinism.
"""

from __future__ import annotations

import math
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from sauh.backtest import BtConfig, run_backtest
from sauh.config import ALLOWED_COINS
from sauh.store import connect
from scripts.diag_step0 import (
    ResultsExpectedRow,
    block_bootstrap_diff_ci,
    compute_dist_stats,
    connect_ro,
    decompose_trade_costs,
    parse_results_md,
    run_sanity_and_task_a,
    run_task_d,
)

from .helpers import make_bars, make_sig

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_connect_ro_forbids_any_writes(tmp_path: Path) -> None:
    db = tmp_path / "ro.db"
    rw = connect(str(db))
    rw.close()

    ro = connect_ro(db)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        ro.execute("INSERT INTO funding VALUES ('BTC', 1, 0.0, 0.0)")
    ro.close()


def test_exact_cost_decomposition_identity() -> None:
    """matched_gross_R - net_R == fee_R + slippage_R + funding_R to machine precision."""
    cfg = BtConfig(
        equity0=1000.0,
        risk_pct=1.0,
        taker_fee=0.00045,
        maker_fee=0.00015,
        slippage_bps=2.0,
        max_leverage=3.0,
        exchange_max_leverage=20,
        sz_decimals=3,
    )
    bars = make_bars(
        [
            (100, 101, 99, 100),
            (100, 100.5, 97.5, 98),  # long stopped out
            (98, 99, 97, 98),
            (98, 98.5, 93.0, 94),  # short hits TP (maker, no exit slip)
            (94, 95, 93, 94),
        ],
        funding=[0.0, 0.0002, 0.0, 0.0001, 0.0],
    )
    sig = make_sig(5, entries={0: (1, 2.0), 2: (-1, 2.0)}, tp_r=2.0)
    res = run_backtest(bars, sig, cfg)
    assert len(res.trades) == 2

    gross_r, d = decompose_trade_costs(res.trades, cfg.slippage_bps)
    assert len(gross_r) == 2
    assert d.identity_error < 1e-12
    assert (d.matched_gross_mean_r - d.net_mean_r) == pytest.approx(
        d.fee_r + d.slippage_r + d.funding_r, abs=1e-12
    )
    assert d.fee_r > 0 and d.slippage_r > 0


def test_compute_dist_stats_hand_values() -> None:
    r = np.array([-1.0, -1.0, 0.5, 2.0, 4.5], dtype=np.float64)
    st = compute_dist_stats(r, seed=7)
    assert st.n == 5
    assert st.mean == pytest.approx(1.0)
    expected_sd = float(np.std(r, ddof=1))
    assert st.sd == pytest.approx(expected_sd)
    assert st.se == pytest.approx(expected_sd / math.sqrt(5))
    assert st.t == pytest.approx(1.0 / (expected_sd / math.sqrt(5)))
    assert st.top3_sum == pytest.approx(4.5 + 2.0 + 0.5)
    assert st.mean_ex_top3 == pytest.approx(-1.0)


def test_parse_results_md_and_sanity_gate_catches_mismatch() -> None:
    results_md = REPO_ROOT / "docs" / "RESULTS.md"
    parsed = parse_results_md(results_md)
    assert len(parsed) == 8
    assert parsed[("ETH", "donchian")].n == 91
    assert parsed[("ETH", "donchian")].expectancy_r_3dp == pytest.approx(0.203)

    # Synthetic bars + deliberately mismatched expected row MUST raise RuntimeError
    rng = np.random.default_rng(1)
    n = 2600
    c = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, n)))
    sb = make_bars(list(zip(c, c * 1.005, c * 0.995, c, strict=True)))
    bars_map = {coin: sb for coin in ALLOWED_COINS}
    bad_expected = {
        (coin, strat): ResultsExpectedRow(
            coin, strat, n=99999, expectancy_r_3dp=0.0, t_stat_2dp=0.0, exp_5bps_3dp=0.0
        )
        for coin in ALLOWED_COINS
        for strat in ("donchian", "rsi_reversion")
    }
    with pytest.raises(RuntimeError, match="SANITY GATE FAILED"):
        run_sanity_and_task_a(bars_map, expected=bad_expected)


def test_block_bootstrap_determinism_and_drift_neutrality() -> None:
    rng = np.random.default_rng(12)
    r_raw = rng.normal(-0.15, 0.5, 400)  # strong negative market drift
    side = np.zeros(400, dtype=np.float64)
    side[::10] = -1.0  # pure short signals at deterministic intervals

    ci1 = block_bootstrap_diff_ci(r_raw, side, block_len=4, n_boot=200, seed=7)
    ci2 = block_bootstrap_diff_ci(r_raw, side, block_len=4, n_boot=200, seed=7)
    assert ci1 == ci2
    # 0 excess return lies comfortably inside the direction-matched CI despite strong bear drift
    assert ci1[0] <= 0.0 <= ci1[1]

    c = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.025, 1000)))
    sb = make_bars(list(zip(c, c * 1.008, c * 0.992, c, strict=True)))
    bars_map = {coin: sb for coin in ALLOWED_COINS}
    d1 = run_task_d(bars_map, n_boot=50, seed=7)
    d2 = run_task_d(bars_map, n_boot=50, seed=7)
    assert len(d1) == len(d2) == 24
    for a, b in zip(d1, d2, strict=True):
        assert a.n_events == b.n_events and a.diff_pct == b.diff_pct
        if math.isfinite(a.boot_ci_lo_pct):
            assert a == b
