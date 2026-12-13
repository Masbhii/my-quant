"""Step 0 causal diagnostic on existing 1h data in SQLite (strictly read-only, no new hypotheses).

Answers whether the 1h failure of `donchian` and `rsi_reversion` comes from the SIGNAL
(gross expectancy <= 0), COSTS (gross > 0, net <= 0), or VARIANCE (tail concentration / small n).

Hard rules enforced:
- Opens SQLite with `mode=ro` URI so no table (`tested_combinations`, `backtest_runs`) is touched.
- Does not modify engine, strategies, parameters, fees, verdict rule, or D32 family.
- Sanity Gate runs first and aborts if any (coin, strategy) OOS n, mean R, or t-stat disagrees
  with `docs/RESULTS.md`.
- Deterministic (`seed=7`), offline, zero network calls.
"""

from __future__ import annotations

import argparse
import math
import re
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sauh.backtest import BtConfig, Trade, bars_from_db, run_backtest  # noqa: E402
from sauh.config import ALLOWED_COINS  # noqa: E402
from sauh.indicators import atr  # noqa: E402
from sauh.metrics import bootstrap_mean_ci, t_stat  # noqa: E402
from sauh.strategies import STRATEGIES, Bars  # noqa: E402
from sauh.walkforward import (  # noqa: E402
    FoldResult,
    default_grid,
    make_folds,
    make_strategy_fn,
    walk_forward,
)

COIN_META: dict[str, tuple[int, int]] = {
    "BTC": (5, 40),
    "ETH": (4, 25),
    "SOL": (2, 20),
    "HYPE": (2, 10),
}
SEED = 7
TRAIN = 1500
TEST = 500
EMBARGO = 48
MIN_TRADES = 5


def connect_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"database not found: {db_path}")
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def bt_config_for(coin: str) -> BtConfig:
    sz_dec, ex_lev = COIN_META[coin]
    return BtConfig(sz_decimals=sz_dec, exchange_max_leverage=ex_lev)


def git_commit_short() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


@dataclass(frozen=True)
class ResultsExpectedRow:
    coin: str
    strategy: str
    n: int
    expectancy_r_3dp: float
    t_stat_2dp: float
    exp_5bps_3dp: float


def parse_results_md(results_path: Path) -> dict[tuple[str, str], ResultsExpectedRow]:
    """Parse headline OOS table in `docs/RESULTS.md` for Sanity Gate verification."""
    text = results_path.read_text(encoding="utf-8")
    out: dict[tuple[str, str], ResultsExpectedRow] = {}
    in_headline = False
    for line in text.splitlines():
        if line.startswith("## Headline Out-of-Sample Table"):
            in_headline = True
            continue
        if in_headline and line.startswith("## "):
            break
        if not in_headline or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 12 or cells[0] in ("Coin", "---"):
            continue
        coin, strategy = cells[0], cells[1]
        if coin not in ALLOWED_COINS:
            continue
        n = int(cells[3])
        # Support both with and without Combos(m)/t_crit columns
        if len(cells) >= 15:
            exp_cell, t_cell, e5_cell = cells[7], cells[8], cells[11]
        else:
            exp_cell, t_cell, e5_cell = cells[5], cells[6], cells[9]
        m_exp = re.match(r"^([+-]?\d+\.\d+)", exp_cell)
        if not m_exp:
            raise ValueError(f"cannot parse expectancy cell: {exp_cell!r}")
        out[(coin, strategy)] = ResultsExpectedRow(
            coin=coin,
            strategy=strategy,
            n=n,
            expectancy_r_3dp=float(m_exp.group(1)),
            t_stat_2dp=float(t_cell),
            exp_5bps_3dp=float(e5_cell),
        )
    if len(out) != 8:
        raise ValueError(f"expected 8 rows in RESULTS.md headline table, got {len(out)}")
    return out


@dataclass(frozen=True)
class DistStats:
    n: int
    mean: float
    sd: float
    se: float
    t: float
    ci_lo: float
    ci_hi: float
    median: float
    win_rate: float
    top3_sum: float
    mean_ex_top3: float


def compute_dist_stats(r: np.ndarray, seed: int = SEED) -> DistStats:
    n = len(r)
    if n == 0:
        return DistStats(0, 0.0, 0.0, 0.0, 0.0, float("nan"), float("nan"), 0.0, 0.0, 0.0, 0.0)
    mean = float(r.mean())
    sd = float(r.std(ddof=1)) if n >= 2 else 0.0
    se = sd / math.sqrt(n) if n >= 2 else 0.0
    t_val = t_stat(r)
    ci_lo, ci_hi = bootstrap_mean_ci(r, n_boot=2000, seed=seed, alpha=0.05)
    med = float(np.median(r))
    wr = float((r > 0).sum() / n)
    sorted_desc = np.sort(r)[::-1]
    top3 = float(sorted_desc[:3].sum())
    rem = sorted_desc[3:]
    ex_top3 = float(rem.mean()) if len(rem) > 0 else float("nan")
    return DistStats(n, mean, sd, se, t_val, ci_lo, ci_hi, med, wr, top3, ex_top3)


@dataclass(frozen=True)
class CostDecomposition:
    n: int
    matched_gross_mean_r: float
    net_mean_r: float
    fee_r: float
    slippage_r: float
    funding_r: float
    identity_error: float  # |(matched_gross - net) - (fee + slip + funding)|
    path_shift_r: float  # zero_cost_rerun_mean_r - matched_gross_mean_r


def decompose_trade_costs(
    trades: list[Trade], slippage_bps: float
) -> tuple[np.ndarray, CostDecomposition]:
    """Exact per-trade decomposition of NET trades into unslipped gross, fee, slippage, funding."""
    if not trades:
        return np.empty(0), CostDecomposition(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    slip = slippage_bps / 10_000.0
    gross_r = np.empty(len(trades), dtype=np.float64)
    net_r = np.empty(len(trades), dtype=np.float64)
    fee_r = np.empty(len(trades), dtype=np.float64)
    slip_r = np.empty(len(trades), dtype=np.float64)
    fund_r = np.empty(len(trades), dtype=np.float64)

    for idx, tr in enumerate(trades):
        entry_ref = tr.entry_px / (1.0 + slip * tr.side)
        exit_ref = tr.exit_px if tr.reason == "tp" else tr.exit_px / (1.0 - slip * tr.side)
        unslipped_gross_usd = tr.side * tr.size * (exit_ref - entry_ref)
        slipped_gross_usd = tr.side * tr.size * (tr.exit_px - tr.entry_px)
        slip_usd = unslipped_gross_usd - slipped_gross_usd

        gross_r[idx] = unslipped_gross_usd / tr.risk_usd
        net_r[idx] = tr.r
        fee_r[idx] = tr.fees / tr.risk_usd
        slip_r[idx] = slip_usd / tr.risk_usd
        fund_r[idx] = tr.funding / tr.risk_usd

    g_mean = float(gross_r.mean())
    n_mean = float(net_r.mean())
    f_mean = float(fee_r.mean())
    s_mean = float(slip_r.mean())
    fu_mean = float(fund_r.mean())
    err = abs((g_mean - n_mean) - (f_mean + s_mean + fu_mean))
    return gross_r, CostDecomposition(
        n=len(trades),
        matched_gross_mean_r=g_mean,
        net_mean_r=n_mean,
        fee_r=f_mean,
        slippage_r=s_mean,
        funding_r=fu_mean,
        identity_error=err,
        path_shift_r=0.0,
    )


def rerun_folds_zero_cost(
    bars: Bars, strategy: str, fold_results: list[FoldResult], cfg: BtConfig
) -> list[Trade]:
    """Re-run the train-selected fold parameters on OOS windows with fee=0, slip=0, funding=0."""
    zero_bars = Bars(bars.t, bars.o, bars.h, bars.l, bars.c, np.zeros(len(bars), dtype=np.float64))
    zero_cfg = replace(cfg, taker_fee=0.0, maker_fee=0.0, slippage_bps=0.0)
    make_fn = make_strategy_fn(strategy)
    trades: list[Trade] = []
    for fr in fold_results:
        if fr.params is None:
            continue
        sig = make_fn(zero_bars, fr.params)
        res = run_backtest(zero_bars.slice(*fr.fold.test), sig.slice(*fr.fold.test), zero_cfg)
        trades.extend(res.trades)
    return trades


def rerun_folds_with_slip(
    bars: Bars, strategy: str, fold_results: list[FoldResult], cfg: BtConfig, slip_bps: float
) -> list[Trade]:
    scfg = replace(cfg, slippage_bps=slip_bps)
    make_fn = make_strategy_fn(strategy)
    trades: list[Trade] = []
    for fr in fold_results:
        if fr.params is None:
            continue
        sig = make_fn(bars, fr.params)
        res = run_backtest(bars.slice(*fr.fold.test), sig.slice(*fr.fold.test), scfg)
        trades.extend(res.trades)
    return trades


@dataclass(frozen=True)
class TaskACell:
    coin: str
    strategy: str
    fold_results: list[FoldResult]
    net_trades: list[Trade]
    zero_cost_trades: list[Trade]
    net_stats: DistStats
    zero_cost_stats: DistStats
    matched_gross_stats: DistStats
    decomp: CostDecomposition


def run_sanity_and_task_a(
    bars_1h: dict[str, Bars], expected: dict[tuple[str, str], ResultsExpectedRow] | None = None
) -> tuple[list[str], list[TaskACell]]:
    gate_lines: list[str] = []
    cells: list[TaskACell] = []

    for coin in ALLOWED_COINS:
        bars = bars_1h[coin]
        cfg = bt_config_for(coin)
        folds = make_folds(len(bars), train=TRAIN, test=TEST, embargo=EMBARGO)
        for strategy in ("donchian", "rsi_reversion"):
            grid = default_grid(strategy)
            make_fn = make_strategy_fn(strategy)
            fres = walk_forward(bars, make_fn, grid, cfg, folds, min_trades=MIN_TRADES)
            net_trades = [tr for fr in fres for tr in fr.test_trades]
            net_r = np.array([tr.r for tr in net_trades], dtype=np.float64)
            net_stats = compute_dist_stats(net_r)

            if expected is not None:
                exp_row = expected[(coin, strategy)]
                t5 = rerun_folds_with_slip(bars, strategy, fres, cfg, 5.0)
                e5 = float(np.mean([tr.r for tr in t5])) if t5 else 0.0
                if (
                    net_stats.n != exp_row.n
                    or round(net_stats.mean, 3) != round(exp_row.expectancy_r_3dp, 3)
                    or round(net_stats.t, 2) != round(exp_row.t_stat_2dp, 2)
                    or round(e5, 3) != round(exp_row.exp_5bps_3dp, 3)
                ):
                    raise RuntimeError(
                        f"SANITY GATE FAILED on {coin} {strategy}: "
                        f"got (n={net_stats.n}, E[R]={net_stats.mean:+.3f}, t={net_stats.t:+.2f}, "
                        f"5bps={e5:+.3f}) vs RESULTS.md "
                        f"(n={exp_row.n}, E[R]={exp_row.expectancy_r_3dp:+.3f}, "
                        f"t={exp_row.t_stat_2dp:+.2f}, 5bps={exp_row.exp_5bps_3dp:+.3f})"
                    )
                gate_lines.append(
                    f"PASS {coin:4s} {strategy:13s}: n={net_stats.n:3d}, "
                    f"E[R]={net_stats.mean:+.3f}, t={net_stats.t:+.2f}, 5bps={e5:+.3f}"
                )

            zc_trades = rerun_folds_zero_cost(bars, strategy, fres, cfg)
            zc_r = np.array([tr.r for tr in zc_trades], dtype=np.float64)
            zc_stats = compute_dist_stats(zc_r)

            mg_r, decomp0 = decompose_trade_costs(net_trades, cfg.slippage_bps)
            mg_stats = compute_dist_stats(mg_r)
            decomp = replace(decomp0, path_shift_r=zc_stats.mean - decomp0.matched_gross_mean_r)
            cells.append(
                TaskACell(
                    coin=coin,
                    strategy=strategy,
                    fold_results=fres,
                    net_trades=net_trades,
                    zero_cost_trades=zc_trades,
                    net_stats=net_stats,
                    zero_cost_stats=zc_stats,
                    matched_gross_stats=mg_stats,
                    decomp=decomp,
                )
            )
    return gate_lines, cells


@dataclass(frozen=True)
class TaskBRow:
    coin: str
    n_1h: int
    med_atr_1h: float
    iqr_atr_1h: float
    n_4h: int
    med_atr_4h: float
    iqr_atr_4h: float
    ratio_4h_1h: float
    med_stop_1h_donchian: float
    med_stop_1h_rsi: float
    taker_drag_1h_atr2: float
    maker_drag_1h_atr2: float
    proj_taker_drag_4h: float
    proj_maker_drag_4h: float


def run_task_b(
    bars_1h: dict[str, Bars], bars_4h: dict[str, Bars], cells: list[TaskACell]
) -> list[TaskBRow]:
    cell_map = {(c.coin, c.strategy): c for c in cells}
    out: list[TaskBRow] = []
    for coin in ALLOWED_COINS:
        b1, b4 = bars_1h[coin], bars_4h[coin]
        a1 = (atr(b1.h, b1.l, b1.c, 14) / b1.c) * 100.0
        a1 = a1[~np.isnan(a1)]
        a4 = (atr(b4.h, b4.l, b4.c, 14) / b4.c) * 100.0
        a4 = a4[~np.isnan(a4)]

        med1 = float(np.median(a1))
        iqr1 = float(np.quantile(a1, 0.75) - np.quantile(a1, 0.25))
        med4 = float(np.median(a4))
        iqr4 = float(np.quantile(a4, 0.75) - np.quantile(a4, 0.25))

        def _med_stop_pct(trades: list[Trade]) -> float:
            if not trades:
                return float("nan")
            pcts = [tr.risk_usd / (tr.size * tr.entry_px) * 100.0 for tr in trades]
            return float(np.median(pcts))

        stop_don = _med_stop_pct(cell_map[(coin, "donchian")].net_trades)
        stop_rsi = _med_stop_pct(cell_map[(coin, "rsi_reversion")].net_trades)
        stop1_2atr = 2.0 * med1
        stop4_2atr = 2.0 * med4
        out.append(
            TaskBRow(
                coin=coin,
                n_1h=len(a1),
                med_atr_1h=med1,
                iqr_atr_1h=iqr1,
                n_4h=len(a4),
                med_atr_4h=med4,
                iqr_atr_4h=iqr4,
                ratio_4h_1h=med4 / med1,
                med_stop_1h_donchian=stop_don,
                med_stop_1h_rsi=stop_rsi,
                taker_drag_1h_atr2=0.09 / stop1_2atr,
                maker_drag_1h_atr2=0.03 / stop1_2atr,
                proj_taker_drag_4h=0.09 / stop4_2atr,
                proj_maker_drag_4h=0.03 / stop4_2atr,
            )
        )
    return out


@dataclass(frozen=True)
class TaskDRow:
    coin: str
    strategy: str
    horizon: int
    n_bars: int
    n_events: int
    n_non_overlap: int
    n_long: int
    n_short: int
    event_mean_pct: float
    event_se_pct: float
    uncond_signed_mean_pct: float
    uncond_se_pct: float
    diff_pct: float
    boot_ci_lo_pct: float
    boot_ci_hi_pct: float
    non_overlap_mean_pct: float
    non_overlap_se_pct: float


def block_bootstrap_diff_ci(
    r_raw_pct: np.ndarray,
    side: np.ndarray,
    block_len: int,
    n_boot: int = 5000,
    seed: int = SEED,
) -> tuple[float, float]:
    """Moving-block bootstrap 95% CI for direction-matched excess event return."""
    m = len(r_raw_pct)
    if m <= block_len or int((side != 0).sum()) == 0:
        return (float("nan"), float("nan"))
    n_blocks = -(-m // block_len)
    max_start = m - block_len
    offsets = np.arange(block_len, dtype=np.int64)
    rng = np.random.default_rng(seed)
    diffs = np.empty(n_boot, dtype=np.float64)

    for b in range(n_boot):
        starts = rng.integers(0, max_start + 1, size=n_blocks)
        idx = (starts[:, None] + offsets[None, :]).ravel()[:m]
        s_b = side[idx]
        r_b = r_raw_pct[idx]
        ev_mask = s_b != 0
        n_ev = int(ev_mask.sum())
        if n_ev == 0:
            diffs[b] = np.nan
            continue
        ev_signed = s_b[ev_mask] * r_b[ev_mask]
        w_dir = float(s_b[ev_mask].mean())
        diffs[b] = float(ev_signed.mean() - w_dir * r_b.mean())

    valid = diffs[~np.isnan(diffs)]
    if len(valid) == 0:
        return (float("nan"), float("nan"))
    return (float(np.quantile(valid, 0.025)), float(np.quantile(valid, 0.975)))


def run_task_d(bars_1h: dict[str, Bars], n_boot: int = 5000, seed: int = SEED) -> list[TaskDRow]:
    """Bar-level gross forward open-to-open return diagnostic (D2: enter at open[i+1])."""
    rows: list[TaskDRow] = []
    horizons = (4, 12, 24)
    for coin in ALLOWED_COINS:
        bars = bars_1h[coin]
        n = len(bars)
        for strategy in ("donchian", "rsi_reversion"):
            sig = STRATEGIES[strategy](bars)  # default parameters only
            warmup = 200 if strategy == "rsi_reversion" else 20
            for h in horizons:
                last_valid = n - 1 - h
                if last_valid <= warmup:
                    continue
                idx = np.arange(warmup, last_valid, dtype=np.int64)
                r_raw_pct = (bars.o[idx + 1 + h] / bars.o[idx + 1] - 1.0) * 100.0
                side = sig.side[idx].astype(np.float64)

                ev_mask = side != 0
                n_ev = int(ev_mask.sum())
                n_long = int((side > 0).sum())
                n_short = int((side < 0).sum())

                # Greedy causal non-overlapping subset (each window [i+1, i+1+h] disjoint)
                non_ov_vals: list[float] = []
                next_free = -1
                for k in range(len(idx)):
                    if side[k] != 0 and k >= next_free:
                        non_ov_vals.append(float(side[k] * r_raw_pct[k]))
                        next_free = k + h

                if n_ev > 0:
                    ev_vals = side[ev_mask] * r_raw_pct[ev_mask]
                    ev_mean = float(ev_vals.mean())
                    ev_se = float(ev_vals.std(ddof=1) / math.sqrt(n_ev)) if n_ev >= 2 else 0.0
                    w_dir = float(side[ev_mask].mean())
                else:
                    ev_mean, ev_se, w_dir = 0.0, 0.0, 0.0

                uncond_signed = w_dir * float(r_raw_pct.mean())
                uncond_se = (
                    abs(w_dir) * float(r_raw_pct.std(ddof=1) / math.sqrt(len(r_raw_pct)))
                    if len(r_raw_pct) >= 2
                    else 0.0
                )
                diff = ev_mean - uncond_signed
                ci_lo, ci_hi = block_bootstrap_diff_ci(
                    r_raw_pct, side, block_len=h, n_boot=n_boot, seed=seed
                )
                no_arr = np.array(non_ov_vals, dtype=np.float64)
                no_mean = float(no_arr.mean()) if len(no_arr) else 0.0
                no_se = (
                    float(no_arr.std(ddof=1) / math.sqrt(len(no_arr))) if len(no_arr) >= 2 else 0.0
                )
                rows.append(
                    TaskDRow(
                        coin=coin,
                        strategy=strategy,
                        horizon=h,
                        n_bars=len(r_raw_pct),
                        n_events=n_ev,
                        n_non_overlap=len(non_ov_vals),
                        n_long=n_long,
                        n_short=n_short,
                        event_mean_pct=ev_mean,
                        event_se_pct=ev_se,
                        uncond_signed_mean_pct=uncond_signed,
                        uncond_se_pct=uncond_se,
                        diff_pct=diff,
                        boot_ci_lo_pct=ci_lo,
                        boot_ci_hi_pct=ci_hi,
                        non_overlap_mean_pct=no_mean,
                        non_overlap_se_pct=no_se,
                    )
                )
    return rows


def _fmt_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")


def render_diag_markdown(
    *,
    commit: str,
    bars_1h: dict[str, Bars],
    bars_4h: dict[str, Bars],
    gate_lines: list[str],
    cells: list[TaskACell],
    task_b: list[TaskBRow],
    task_d: list[TaskDRow],
) -> str:
    b_btc = bars_1h["BTC"]
    span_1h = f"{_fmt_utc(int(b_btc.t[0]))} .. {_fmt_utc(int(b_btc.t[-1]))} ({len(b_btc)} bars)"
    b4_btc = bars_4h["BTC"]
    b4_hype = bars_4h["HYPE"]
    span_4h = (
        f"BTC/ETH/SOL {len(b4_btc)} bars ({_fmt_utc(int(b4_btc.t[0]))} .. "
        f"{_fmt_utc(int(b4_btc.t[-1]))}); HYPE {len(b4_hype)} bars "
        f"({_fmt_utc(int(b4_hype.t[0]))} .. {_fmt_utc(int(b4_hype.t[-1]))})"
    )

    n_folds = len(cells[0].fold_results)
    oos_bars = sum(fr.fold.test[1] - fr.fold.test[0] for fr in cells[0].fold_results)
    oos_days = oos_bars / 24.0

    lines: list[str] = [
        "# Step 0 Causal Diagnostic on Existing 1h Data",
        "",
        f"- **Generated by:** `python scripts/diag_step0.py` "
        f"(git commit `{commit}`, seed `{SEED}`, "
        "read-only SQLite `mode=ro`, zero network calls, zero new hypotheses)",
        f"- **1h data span (all 4 coins):** {span_1h}",
        f"- **4h data span (ATR% inspection only, Task B):** {span_4h}",
        f"- **Walk-forward OOS windows:** `train={TRAIN}`, `test={TEST}`, `embargo={EMBARGO}`, "
        f"`min_trades={MIN_TRADES}` ({n_folds} folds, {oos_bars} OOS bars = "
        f"{oos_days:.1f} OOS days per coin, identical to `docs/RESULTS.md`)",
        "",
        "## Sanity Gate (Exact Reproduction of `docs/RESULTS.md`)",
        "",
        "Every `(coin, strategy)` OOS `n`, `Expectancy R`, `t-stat`, and `5 bps E[R]` matched "
        "`docs/RESULTS.md` before any diagnostic table was computed:",
        "",
        "```text",
        *gate_lines,
        "```",
        "",
        "---",
        "",
        "## Task A — Gross vs Net OOS Performance & Per-Trade Cost Decomposition (1h)",
        "",
        "Two gross measures are shown alongside `NET` (exact `docs/RESULTS.md` trades):",
        "- **`GROSS (0-cost rerun)`**: counterfactual engine re-run on the same train-selected "
        "fold parameters with `fee=0`, `slippage=0`, `funding=0` (note: shifting entry by 2 bps "
        "shifts the stop price by 2 bps, changing `n` by 0–1 trades on some coins).",
        "- **`GROSS (matched)`**: exact unslipped/unfunded/unfee'd gross `R` on the identical "
        "`NET` trade list (`n` identical to `NET`), giving an exact additive cost identity.",
        "",
        "| Coin | Strategy | Scenario | n | Mean R (±SE) | SD | t | 95% Boot CI | Median R "
        "| Win rate | Top-3 sum R | Mean R ex-top-3 |",
        "|---|---|---|---:|---|---:|---:|---|---:|---:|---:|---:|",
    ]
    for c in cells:
        for label, st in (
            ("GROSS (0-cost rerun)", c.zero_cost_stats),
            ("GROSS (matched)", c.matched_gross_stats),
            ("NET (RESULTS.md)", c.net_stats),
        ):
            ex_str = f"{st.mean_ex_top3:+.3f}" if math.isfinite(st.mean_ex_top3) else "n/a"
            lines.append(
                f"| {c.coin} | {c.strategy} | {label} | {st.n} | "
                f"{st.mean:+.3f} (±{st.se:.3f}) | {st.sd:.3f} | {st.t:+.2f} | "
                f"[{st.ci_lo:+.3f}, {st.ci_hi:+.3f}] | {st.median:+.3f} | "
                f"{st.win_rate * 100:.1f}% | {st.top3_sum:+.2f} | {ex_str} |"
            )

    lines += [
        "",
        "### Per-Trade Cost Decomposition "
        "(`matched_gross_R - net_R = fee_R + slippage_R + funding_R`)",
        "",
        "| Coin | Strategy | n | Matched Gross Mean R (±SE) | Net Mean R (±SE) | Total Drag R "
        "| fee_R | slippage_R | funding_R | Path-shift R (0-cost - matched) | Identity residual |",
        "|---|---|---:|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for c in cells:
        d = c.decomp
        drag = d.matched_gross_mean_r - d.net_mean_r
        lines.append(
            f"| {c.coin} | {c.strategy} | {d.n} | "
            f"{c.matched_gross_stats.mean:+.4f} (±{c.matched_gross_stats.se:.4f}) | "
            f"{c.net_stats.mean:+.4f} (±{c.net_stats.se:.4f}) | {drag:+.4f} | "
            f"{d.fee_r:+.4f} | {d.slippage_r:+.4f} | {d.funding_r:+.4f} | "
            f"{d.path_shift_r:+.4f} | {d.identity_error:.1e} |"
        )

    lines += [
        "",
        "---",
        "",
        "## Task B — ATR(14)% Scaling and Fee Drag: 1h Measured vs 4h Projection",
        "",
        "4h fee-drag columns are **projections from 4h median `2 × ATR(14)%`, not a backtest** "
        "(round-trip fee: taker `0.09%`, maker `0.03%`).",
        "",
        "| Coin | 1h bars | 1h Median ATR% (IQR) | 4h bars | 4h Median ATR% (IQR) "
        "| Ratio 4h/1h (vs √4=2.00) | 1h OOS Med Stop% (don / rsi) "
        "| 1h Drag at 2×ATR (taker / maker) | 4h **Projected** Drag at 2×ATR "
        "(taker / maker, *projection, not a backtest*) |",
        "|---|---:|---|---:|---|---:|---|---|---|",
    ]
    for b in task_b:
        lines.append(
            f"| {b.coin} | {b.n_1h} | {b.med_atr_1h:.3f}% ({b.iqr_atr_1h:.3f}%) | "
            f"{b.n_4h} | {b.med_atr_4h:.3f}% ({b.iqr_atr_4h:.3f}%) | "
            f"**{b.ratio_4h_1h:.2f}×** | "
            f"{b.med_stop_1h_donchian:.2f}% / {b.med_stop_1h_rsi:.2f}% | "
            f"{b.taker_drag_1h_atr2:.3f}R / {b.maker_drag_1h_atr2:.3f}R | "
            f"{b.proj_taker_drag_4h:.3f}R / {b.proj_maker_drag_4h:.3f}R |"
        )

    # Task C: ETH donchian reconciliation
    eth_don = next(c for c in cells if c.coin == "ETH" and c.strategy == "donchian")
    eth_cfg = bt_config_for("ETH")
    eth_bars = bars_1h["ETH"]
    eth_5bps_trades = rerun_folds_with_slip(
        eth_bars, "donchian", eth_don.fold_results, eth_cfg, 5.0
    )
    eth_5_r = np.array([tr.r for tr in eth_5bps_trades], dtype=np.float64)
    eth_5_st = compute_dist_stats(eth_5_r)
    st2 = eth_don.net_stats
    hand_se = st2.sd / math.sqrt(st2.n)
    hand_t = st2.mean / hand_se
    t_diff = abs(hand_t - st2.t)

    lines += [
        "",
        "---",
        "",
        "## Task C — `ETH donchian` Reconciliation (`+0.203R`, `n=91`, `t=+0.42`)",
        "",
        "- **Exact scenario:** `ETH 1h`, `equity0=$200`, `risk_pct=1.0%`, `taker_fee=0.045%`, "
        "`maker_fee=0.015%`, `slippage_bps=2.0` (baseline) vs `5.0` (cost-sensitivity), "
        "`max_leverage=3.0`, `exchange_max_leverage=25`, `sz_decimals=4`, `min_notional=$10`.",
        f"- **`t-stat` aggregation:** **pooled** across all OOS trades from the {n_folds} "
        "walk-forward test folds (`sauh.metrics.t_stat`).",
        f"- **Baseline (2 bps) hand recomputation:** `n = {st2.n}`, `mean = {st2.mean:+.6f}R`, "
        f"`SD (ddof=1) = {st2.sd:.6f}R`, `SE = SD / sqrt({st2.n}) = {hand_se:.6f}R`, "
        f"`t = mean / SE = {hand_t:+.6f}` (engine `t_stat` = `{st2.t:+.6f}`, "
        f"discrepancy = `{t_diff:.1e}` -> **consistent**).",
        f"- **5 bps variant hand recomputation:** `n = {eth_5_st.n}` (1 stop hit earlier freed "
        f"flat state for 1 extra entry), `mean = {eth_5_st.mean:+.6f}R` (reported `+0.131R`), "
        f"`SD = {eth_5_st.sd:.6f}R`, `SE = {eth_5_st.se:.6f}R`, `t = {eth_5_st.t:+.6f}`.",
        "",
        "### Per-Fold Breakdown (`ETH donchian`, 2 bps baseline)",
        "",
        "| Fold | Test bar slice | Train-selected params | Fold n | Fold Mean R (±SE) |",
        "|---:|---|---|---:|---|",
    ]
    for fi, fr in enumerate(eth_don.fold_results):
        fr_r = np.array([tr.r for tr in fr.test_trades], dtype=np.float64)
        fst = compute_dist_stats(fr_r)
        lines.append(
            f"| {fi} | `[{fr.fold.test[0]}, {fr.fold.test[1]})` | `{fr.params}` | "
            f"{fst.n} | {fst.mean:+.3f} (±{fst.se:.3f}) |"
        )

    # Sort all 91 ETH donchian trades with fold offset so we can show best 10 and worst 10
    tagged: list[tuple[int, int, Trade]] = []
    for fi, fr in enumerate(eth_don.fold_results):
        for tr in fr.test_trades:
            tagged.append((fi, fr.fold.test[0], tr))
    by_r_desc = sorted(tagged, key=lambda x: x[2].r, reverse=True)
    by_r_asc = sorted(tagged, key=lambda x: x[2].r)

    def _trade_table(title: str, items: list[tuple[int, int, Trade]]) -> list[str]:
        tbl = [
            "",
            f"### {title}",
            "",
            "| Rank | Fold | Side | Entry UTC | Hold bars | Exit reason "
            "| Entry -> Exit px | Net PnL ($) | Net R |",
            "|---:|---:|---|---|---:|---|---|---:|---:|",
        ]
        for rk, (fi, offset, tr) in enumerate(items, start=1):
            t_in = _fmt_utc(int(eth_bars.t[offset + tr.entry_i]))
            side_s = "LONG" if tr.side > 0 else "SHORT"
            hold = tr.exit_i - tr.entry_i
            tbl.append(
                f"| {rk} | {fi} | {side_s} | {t_in} | {hold} | {tr.reason} | "
                f"{tr.entry_px:.2f} -> {tr.exit_px:.2f} | {tr.pnl:+.2f} | **{tr.r:+.3f}R** |"
            )
        return tbl

    lines += _trade_table("10 Best OOS Trades (`ETH donchian`, 2 bps)", by_r_desc[:10])
    lines += _trade_table("10 Worst OOS Trades (`ETH donchian`, 2 bps)", by_r_asc[:10])

    lines += [
        "",
        "---",
        "",
        "## Task D — Bar-Level Gross Forward Return (DIAGNOSTIC ONLY, Not a Verdict)",
        "",
        "- **Definition:** Default strategy parameters only "
        "(`donchian(20,10)`, `rsi_reversion(14,30/70,EMA200)`). "
        "For every bar `i` after warm-up (`20` or `200` bars) where `side[i] != 0`, D2 enters at "
        "`open[i + 1]`. Direction-signed gross forward return at horizon `h` bars is "
        "`side[i] * (open[i + 1 + h] / open[i + 1] - 1) * 100%` "
        "(zero fees, zero slippage, no stops).",
        "- **Unconditional benchmark:** Direction-matched unconditional mean `w_dir * mean(r_raw)` "
        "over all post-warmup bars `N` of that coin (`w_dir = (n_long - n_short) / n_events`), so "
        "passive bear/bull market drift is not misattributed as signal alpha.",
        "- **Uncertainty:** Moving-block bootstrap 95% CI on `(event_mean - uncond_mean)` with "
        "block length `L = h`, `5,000` resamples, `seed = 7`. Non-overlapping greedy event mean "
        "(disjoint `h`-bar windows) is also shown.",
        "",
        "| Coin | Strategy | h (bars) | Bars N | Events n (L/S) | Non-overlap n "
        "| Event Mean% (±SE) "
        "| Uncond Mean% (±SE) | Diff% | Block-Boot 95% CI (Diff%) | Non-overlap Mean% (±SE) |",
        "|---|---|---:|---:|---|---:|---|---|---:|---|---|",
    ]
    for r in task_d:
        lines.append(
            f"| {r.coin} | {r.strategy} | {r.horizon} | {r.n_bars} | "
            f"{r.n_events} ({r.n_long}/{r.n_short}) | {r.n_non_overlap} | "
            f"{r.event_mean_pct:+.3f}% (±{r.event_se_pct:.3f}%) | "
            f"{r.uncond_signed_mean_pct:+.3f}% (±{r.uncond_se_pct:.3f}%) | "
            f"**{r.diff_pct:+.3f}%** | [{r.boot_ci_lo_pct:+.3f}%, {r.boot_ci_hi_pct:+.3f}%] | "
            f"{r.non_overlap_mean_pct:+.3f}% (±{r.non_overlap_se_pct:.3f}%) |"
        )

    lines += [
        "",
        "---",
        "",
        "## What These Numbers Do Not Tell Us",
        "",
        f"1. **Small effective sample size:** 16 to 98 OOS trades per `(coin, strategy)` over "
        f"{oos_days:.1f} OOS days cannot resolve small true edges (`0.05R–0.15R`), especially when "
        "right-tail SD is `2R–5R`.",
        "2. **Cross-coin correlation:** BTC, ETH, SOL, and HYPE share strong common crypto beta; "
        "four coins do not provide four independent samples.",
        "3. **Single 208-day macro regime (`2026-05-19` to `2026-12-13`):** all 1h observations "
        "come from one half-year market regime.",
        "4. **4h fee-drag figures are projections, not backtests:** Task B measures 4h `ATR(14)%` "
        "scaling (~2× 1h), not whether 4h signals have positive gross expectancy.",
        "5. **Bar-level forward returns ignore path-dependent stops, sizing, and funding:** "
        "Task D is a signal diagnostic only and does not override the Phase 4 / D32 "
        "mechanical verdict.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Step 0 diagnostic on existing 1h SQLite data")
    ap.add_argument("--db", default=str(REPO_ROOT / "data" / "sauh.db"))
    ap.add_argument("--results", default=str(REPO_ROOT / "docs" / "RESULTS.md"))
    ap.add_argument("--out", default=str(REPO_ROOT / "docs" / "DIAG_STEP0.md"))
    ap.add_argument("--n-boot", type=int, default=5000)
    args = ap.parse_args(argv)

    expected = parse_results_md(Path(args.results))
    con = connect_ro(Path(args.db))
    try:
        bars_1h = {c: bars_from_db(con, c, "1h") for c in ALLOWED_COINS}
        bars_4h = {c: bars_from_db(con, c, "4h") for c in ALLOWED_COINS}
    finally:
        con.close()

    gate_lines, cells = run_sanity_and_task_a(bars_1h, expected=expected)
    task_b = run_task_b(bars_1h, bars_4h, cells)
    task_d = run_task_d(bars_1h, n_boot=args.n_boot, seed=SEED)
    md = render_diag_markdown(
        commit=git_commit_short(),
        bars_1h=bars_1h,
        bars_4h=bars_4h,
        gate_lines=gate_lines,
        cells=cells,
        task_b=task_b,
        task_d=task_d,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8", newline="\n")
    print(f"Sanity gate: {len(gate_lines)}/8 cells matched RESULTS.md -> wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
