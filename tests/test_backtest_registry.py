"""Tests for immutable backtest run registry, trades/equity replay, multiple-testing correction,
and CLI `sauh runs` / `sauh compare`.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from sauh.backtest import BtConfig, bars_from_db, run_backtest
from sauh.cli import EXIT_OK, EXIT_RUNTIME, main
from sauh.hl_info import HOUR_MS
from sauh.journal import (
    count_tested_combinations,
    list_backtest_runs,
    load_backtest_run,
    save_backtest_run,
)
from sauh.metrics import Summary, adjusted_t_threshold, evaluate_verdict, summarize
from sauh.store import connect, upsert_candles
from sauh.strategies import donchian_breakout
from sauh.types import Candle


def _seed_db(db_path: Path, n: int = 300, seed: int = 9) -> None:
    rng = np.random.default_rng(seed)
    c = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.012, n)))
    o = np.concatenate([[100.0], c[:-1]]) * (1.0 + rng.normal(0.0, 0.001, n))
    h = np.maximum(o, c) * (1.0 + rng.uniform(0.0, 0.006, n))
    lo = np.minimum(o, c) * (1.0 - rng.uniform(0.0, 0.006, n))
    t0 = 1_700_000_000_000
    candles = [
        Candle(
            "SOL",
            "1h",
            t0 + i * HOUR_MS,
            t0 + (i + 1) * HOUR_MS - 1,
            float(o[i]),
            float(h[i]),
            float(lo[i]),
            float(c[i]),
            100.0,
            10,
        )
        for i in range(n)
    ]
    con = connect(str(db_path))
    upsert_candles(con, candles)
    con.close()


def test_same_run_twice_produces_identical_hash_and_reopens_without_rerun(tmp_path: Path) -> None:
    db = tmp_path / "reg.db"
    _seed_db(db)
    con = connect(str(db))
    bars = bars_from_db(con, "SOL", "1h")
    cfg = BtConfig(equity0=200.0, sz_decimals=2, exchange_max_leverage=20)
    params = {"entry_n": 15, "exit_n": 5}
    res = run_backtest(bars, donchian_breakout(bars, **params), cfg)
    s = summarize(res, cfg.equity0)

    r1 = save_backtest_run(
        con,
        strategy="donchian",
        coin="SOL",
        interval="1h",
        params=params,
        cfg=cfg,
        bars=bars,
        res=res,
        summary=s,
        ts_ms=1_700_000_000_000,
        git_commit="abc1234",
    )
    r2 = save_backtest_run(
        con,
        strategy="donchian",
        coin="SOL",
        interval="1h",
        params=params,
        cfg=cfg,
        bars=bars,
        res=res,
        summary=s,
        ts_ms=1_700_000_060_000,  # different timestamp, identical inputs
        git_commit="abc1234",
    )
    assert r1.id != r2.id
    assert r1.run_hash == r2.run_hash
    assert r1.data_fingerprint == r2.data_fingerprint
    assert count_tested_combinations(con, "SOL") == 1  # same combo counted once

    # Reopen directly from SQLite without re-running backtest
    loaded = load_backtest_run(con, r1.id)
    assert loaded is not None
    assert loaded.meta.run_hash == r1.run_hash
    assert len(loaded.trades) == len(res.trades)
    assert np.allclose(loaded.equity, res.equity, atol=1e-12)
    assert np.array_equal(loaded.bar_times, bars.t)
    con.close()


def test_old_run_cannot_be_overwritten_or_deleted(tmp_path: Path) -> None:
    db = tmp_path / "immut.db"
    _seed_db(db)
    con = connect(str(db))
    bars = bars_from_db(con, "SOL", "1h")
    cfg = BtConfig(equity0=200.0, sz_decimals=2, exchange_max_leverage=20)
    res = run_backtest(bars, donchian_breakout(bars, entry_n=10, exit_n=5), cfg)
    s = summarize(res, cfg.equity0)
    stored = save_backtest_run(
        con,
        strategy="donchian",
        coin="SOL",
        interval="1h",
        params={"entry_n": 10, "exit_n": 5},
        cfg=cfg,
        bars=bars,
        res=res,
        summary=s,
        ts_ms=1_700_000_000_000,
    )

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("UPDATE backtest_runs SET strategy='hacked' WHERE id=?", (stored.id,))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("DELETE FROM backtest_runs WHERE id=?", (stored.id,))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("UPDATE backtest_trades SET pnl=9999.0 WHERE run_id=?", (stored.id,))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("DELETE FROM backtest_trades WHERE run_id=?", (stored.id,))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("UPDATE backtest_equity SET equity=9999.0 WHERE run_id=?", (stored.id,))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("DELETE FROM backtest_equity WHERE run_id=?", (stored.id,))

    assert len(list_backtest_runs(con)) == 1
    con.close()


def test_multiple_testing_verdict_correction() -> None:
    """Bonferroni correction raises t_crit with tested combinations per coin (D32)."""
    assert adjusted_t_threshold(1) == pytest.approx(2.0)
    assert adjusted_t_threshold(18) == pytest.approx(2.991, abs=0.01)
    assert adjusted_t_threshold(36) == pytest.approx(3.197, abs=0.01)
    assert adjusted_t_threshold(54) == pytest.approx(3.312, abs=0.01)

    borderline = Summary(
        trades=60,
        win_rate=0.5,
        win_rate_ci=(0.37, 0.63),
        expectancy_r=0.35,
        expectancy_ci=(0.08, 0.62),
        t_stat=2.50,
        profit_factor=1.6,
        max_drawdown_pct=6.0,
        total_return_pct=15.0,
        exposure_pct=30.0,
        fees_usd=1.0,
        funding_usd=0.0,
        losing_streak=3,
    )
    # Passes at m=1 (t_crit=2.0), rejected at m=36 (t_crit=3.20)
    assert evaluate_verdict(borderline, 0.15, 0.20, n_combinations=1) == "edge supported"
    assert evaluate_verdict(borderline, 0.15, 0.20, n_combinations=36) == "not supported"


def test_cli_runs_and_compare(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli_reg.db"
    _seed_db(db)

    # Run 1 and Run 2 (identical params -> identical run_hash)
    assert (
        main(
            [
                "backtest",
                "--strategy",
                "donchian",
                "--coin",
                "SOL",
                "--params",
                "entry_n=10,exit_n=5",
                "--db",
                str(db),
                "--json",
            ]
        )
        == EXIT_OK
    )
    out1 = json.loads(capsys.readouterr().out)

    assert (
        main(
            [
                "backtest",
                "--strategy",
                "donchian",
                "--coin",
                "SOL",
                "--params",
                "entry_n=10,exit_n=5",
                "--db",
                str(db),
                "--json",
            ]
        )
        == EXIT_OK
    )
    out2 = json.loads(capsys.readouterr().out)
    assert out1["run_id"] == 1 and out2["run_id"] == 2
    assert out1["run_hash"] == out2["run_hash"]

    # Run 3 with different params -> increments tested_combinations to 2
    assert (
        main(
            [
                "backtest",
                "--strategy",
                "donchian",
                "--coin",
                "SOL",
                "--params",
                "entry_n=20,exit_n=10",
                "--db",
                str(db),
                "--json",
            ]
        )
        == EXIT_OK
    )
    out3 = json.loads(capsys.readouterr().out)
    assert out3["tested_combinations"] == 2 and out3["run_hash"] != out1["run_hash"]

    # `sauh runs`
    assert main(["runs", "--db", str(db), "--json"]) == EXIT_OK
    runs_out = json.loads(capsys.readouterr().out)
    assert len(runs_out["runs"]) == 3 and runs_out["tested_combinations"]["SOL"] == 2

    # `sauh compare 1 2` (same hash) & `sauh compare 1 3` (different params)
    assert main(["compare", "1", "2", "--db", str(db), "--json"]) == EXIT_OK
    cmp12 = json.loads(capsys.readouterr().out)
    assert cmp12["same_run_hash"] is True and cmp12["deltas_b_minus_a"]["trades"] == 0

    assert main(["compare", "1", "3", "--db", str(db), "--json"]) == EXIT_OK
    cmp13 = json.loads(capsys.readouterr().out)
    assert cmp13["same_run_hash"] is False and cmp13["same_data_fingerprint"] is True
    assert cmp13["equity_points_loaded"] == {"a": 300, "b": 300}

    # Missing run ID -> exit 1
    assert main(["compare", "1", "999", "--db", str(db), "--json"]) == EXIT_RUNTIME
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "RUN_NOT_FOUND"
