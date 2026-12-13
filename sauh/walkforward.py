"""Walk-forward evaluation: choose parameters on train only, judge them on the next window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from .backtest import BtConfig, Trade, run_backtest
from .indicators import atr, donchian_high, donchian_low
from .metrics import Summary, adjusted_t_threshold, evaluate_verdict, summarize_trades
from .strategies import STRATEGIES, Bars, Signals, param_grid


@dataclass(frozen=True)
class Fold:
    train: tuple[int, int]
    test: tuple[int, int]


def make_folds(
    n: int, train: int, test: int, step: int | None = None, embargo: int = 0
) -> list[Fold]:
    """Rolling folds. `embargo` bars between train and test stop trade overlap leaking across."""
    if min(train, test) <= 0 or embargo < 0:
        raise ValueError("train and test must be positive, embargo non-negative")
    step = step or test
    folds, start = [], 0
    while start + train + embargo + test <= n:
        a, b = start + train + embargo, start + train + embargo + test
        folds.append(Fold((start, start + train), (a, b)))
        start += step
    return folds


@dataclass
class FoldResult:
    fold: Fold
    params: dict[str, Any] | None
    train_score: float
    test_trades: list[Trade]


MakeSignals = Callable[[Bars, dict[str, Any]], Signals]


def _score(trades: list[Trade], min_trades: int) -> float:
    if len(trades) < min_trades:
        return float("-inf")
    return float(np.mean([t.r for t in trades]))


def walk_forward(
    bars: Bars,
    make_signals: MakeSignals,
    grid: list[dict[str, Any]],
    cfg: BtConfig,
    folds: list[Fold],
    min_trades: int = 10,
) -> list[FoldResult]:
    """Signals are computed once on the full causal history and then sliced, so indicator
    warm-up never reads the future and every window sees correct lookbacks."""
    sigs = [make_signals(bars, p) for p in grid]
    out: list[FoldResult] = []
    for fold in folds:
        best_i, best = -1, float("-inf")
        for gi, sig in enumerate(sigs):
            res = run_backtest(bars.slice(*fold.train), sig.slice(*fold.train), cfg)
            sc = _score(res.trades, min_trades)
            if sc > best:
                best_i, best = gi, sc
        if best_i < 0:
            out.append(FoldResult(fold, None, best, []))
            continue
        test = run_backtest(bars.slice(*fold.test), sigs[best_i].slice(*fold.test), cfg)
        out.append(FoldResult(fold, grid[best_i], best, test.trades))
    return out


# Small parameter grids (<= 36 combinations each, D16).
DEFAULT_GRID_SPECS: dict[str, dict[str, list[Any]]] = {
    "donchian": {
        "entry_n": [15, 20, 30],
        "exit_n": [5, 10],
        "atr_mult": [1.5, 2.0, 2.5],
    },
    "rsi_reversion": {
        "rsi_n": [10, 14],
        "oversold": [25.0, 30.0, 35.0],
        "atr_mult": [1.5, 2.0, 2.5],
        "max_hold": [24, 48],
    },
}


def default_grid(strategy: str) -> list[dict[str, Any]]:
    if strategy not in DEFAULT_GRID_SPECS:
        raise ValueError(f"unknown strategy: {strategy}")
    grid = list(param_grid(DEFAULT_GRID_SPECS[strategy]))
    assert len(grid) <= 36
    return grid


def make_strategy_fn(strategy: str) -> MakeSignals:
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy: {strategy}")
    fn = STRATEGIES[strategy]

    def _build(bars: Bars, params: dict[str, Any]) -> Signals:
        p = dict(params)
        if strategy == "rsi_reversion" and "oversold" in p and "overbought" not in p:
            p["overbought"] = 100.0 - float(p["oversold"])
        return fn(bars, **p)

    return _build


def min_embargo_for_grid(strategy: str, grid: list[dict[str, Any]]) -> int:
    if strategy == "rsi_reversion":
        return max(int(p.get("max_hold", 24)) for p in grid)
    return 48


@dataclass(frozen=True)
class CostRow:
    label: str
    slippage_bps: float
    taker_fee: float
    maker_fee: float
    trades: int
    expectancy_r: float
    expectancy_ci: tuple[float, float]
    total_return_pct: float


def cost_sensitivity(
    bars: Bars,
    make_signals: MakeSignals,
    fold_results: list[FoldResult],
    cfg: BtConfig,
    seed: int = 7,
) -> list[CostRow]:
    """Re-evaluate the already-selected OOS fold parameters under different fee/slippage levels."""
    scenarios = [
        ("taker_0bps", 0.0, cfg.taker_fee, cfg.maker_fee),
        ("taker_2bps", 2.0, cfg.taker_fee, cfg.maker_fee),
        ("taker_5bps", 5.0, cfg.taker_fee, cfg.maker_fee),
        ("taker_10bps", 10.0, cfg.taker_fee, cfg.maker_fee),
        ("maker_2bps", 2.0, cfg.maker_fee, cfg.maker_fee),
    ]
    sig_cache: dict[tuple[tuple[str, Any], ...], Signals] = {}
    for fr in fold_results:
        if fr.params is not None:
            key = tuple(sorted(fr.params.items()))
            if key not in sig_cache:
                sig_cache[key] = make_signals(bars, fr.params)

    rows: list[CostRow] = []
    total_bars = sum(fr.fold.test[1] - fr.fold.test[0] for fr in fold_results)
    for label, slip, tf, mf in scenarios:
        scfg = replace(cfg, slippage_bps=slip, taker_fee=tf, maker_fee=mf)
        trades: list[Trade] = []
        for fr in fold_results:
            if fr.params is None:
                continue
            sig = sig_cache[tuple(sorted(fr.params.items()))]
            res = run_backtest(bars.slice(*fr.fold.test), sig.slice(*fr.fold.test), scfg)
            trades.extend(res.trades)
        s = summarize_trades(trades, cfg.equity0, total_bars=total_bars, seed=seed)
        rows.append(
            CostRow(
                label=label,
                slippage_bps=slip,
                taker_fee=tf,
                maker_fee=mf,
                trades=s.trades,
                expectancy_r=s.expectancy_r,
                expectancy_ci=s.expectancy_ci,
                total_return_pct=s.total_return_pct,
            )
        )
    return rows


def realized_volatility(close: np.ndarray, window: int = 24) -> np.ndarray:
    """Strictly causal rolling standard deviation of 1-bar log returns (D28)."""
    n = len(close)
    out = np.full(n, np.nan, dtype=np.float64)
    if n <= window:
        return out
    lr = np.diff(np.log(close))
    for i in range(window, n):
        out[i] = float(np.std(lr[i - window : i], ddof=1))
    return out


@dataclass(frozen=True)
class RegimeSplit:
    median_rv: float
    trending: Summary  # high-volatility half (rv >= median)
    ranging: Summary  # low-volatility half (rv < median)


def regime_split(
    bars: Bars,
    fold_results: list[FoldResult],
    equity0: float,
    window: int = 24,
    seed: int = 7,
) -> RegimeSplit:
    """Split OOS trades by causal 24-bar realized volatility at trade entry (D28)."""
    rv = realized_volatility(bars.c, window=window)
    oos_indices = np.concatenate(
        [np.arange(fr.fold.test[0], fr.fold.test[1]) for fr in fold_results]
    )
    valid_rv = rv[oos_indices]
    valid_rv = valid_rv[~np.isnan(valid_rv)]
    med = float(np.median(valid_rv)) if len(valid_rv) else 0.0

    trending_trades: list[Trade] = []
    ranging_trades: list[Trade] = []
    for fr in fold_results:
        offset = fr.fold.test[0]
        for t in fr.test_trades:
            bar_idx = offset + t.entry_i
            val = rv[bar_idx]
            if np.isnan(val) or val < med:
                ranging_trades.append(t)
            else:
                trending_trades.append(t)

    half_bars = len(oos_indices) // 2
    return RegimeSplit(
        median_rv=med,
        trending=summarize_trades(trending_trades, equity0, total_bars=half_bars, seed=seed),
        ranging=summarize_trades(ranging_trades, equity0, total_bars=half_bars, seed=seed),
    )


def buy_and_hold_return_pct(bars: Bars, folds: list[Fold]) -> float:
    if not folds:
        return 0.0
    a = folds[0].test[0]
    b = folds[-1].test[1]
    if b <= a or bars.o[a] <= 0:
        return 0.0
    return float((bars.c[b - 1] / bars.o[a] - 1.0) * 100.0)


@dataclass(frozen=True)
class CoinFlipBaseline:
    n_reps: int
    median_r: float
    p95_r: float
    mean_trades: float


def coin_flip_baseline(
    bars: Bars,
    strategy: str,
    folds: list[Fold],
    cfg: BtConfig,
    oos_trades_count: int,
    n_reps: int = 200,
    seed: int = 7,
) -> CoinFlipBaseline:
    """Seeded coin-flip entry baseline with the same exits and risk sizing over the OOS span."""
    if not folds:
        return CoinFlipBaseline(n_reps, 0.0, 0.0, 0.0)
    a, b = folds[0].test[0], folds[-1].test[1]
    oos_bars = bars.slice(a, b)
    n = len(oos_bars)
    a_full = atr(bars.h, bars.l, bars.c, 14)[a:b]
    stop_base = 2.0 * np.nan_to_num(a_full, nan=0.0)
    valid = ~np.isnan(a_full) & (stop_base > 0)

    if strategy == "donchian":
        xl = donchian_low(bars.l, 10)[a:b]
        xs = donchian_high(bars.h, 10)[a:b]
        exit_l = np.nan_to_num(xl, nan=-np.inf) > oos_bars.c
        exit_s = oos_bars.c > np.nan_to_num(xs, nan=np.inf)
        max_hold: int | None = None
    else:
        exit_l = np.zeros(n, dtype=bool)
        exit_s = np.zeros(n, dtype=bool)
        max_hold = 24

    target_entries = max(10, oos_trades_count)
    p_entry = min(0.25, max(0.005, target_entries / max(1, n)))

    rng = np.random.default_rng(seed)
    exps = np.empty(n_reps, dtype=np.float64)
    counts = np.empty(n_reps, dtype=np.float64)
    for rep in range(n_reps):
        u = rng.random(n)
        dirs = rng.choice(np.array([-1, 1], dtype=np.int8), size=n)
        side = np.where(valid & (u < p_entry), dirs, 0).astype(np.int8)
        stop_dist = np.where(side != 0, stop_base, 0.0)
        sig = Signals(side, stop_dist, exit_l, exit_s, max_hold=max_hold)
        res = run_backtest(oos_bars, sig, cfg)
        counts[rep] = len(res.trades)
        exps[rep] = float(np.mean([t.r for t in res.trades])) if res.trades else 0.0

    return CoinFlipBaseline(
        n_reps=n_reps,
        median_r=float(np.median(exps)),
        p95_r=float(np.quantile(exps, 0.95)),
        mean_trades=float(np.mean(counts)),
    )


@dataclass(frozen=True)
class EvaluationReport:
    coin: str
    strategy: str
    interval: str
    total_bars: int
    oos_bars: int
    n_folds: int
    grid_size: int
    tested_combinations: int
    t_threshold: float
    oos_summary: Summary
    costs: list[CostRow]
    regimes: RegimeSplit
    buy_hold_pct: float
    coin_flip: CoinFlipBaseline
    verdict: str


def evaluate_strategy(
    bars: Bars,
    coin: str,
    strategy: str,
    interval: str,
    cfg: BtConfig,
    train: int = 1500,
    test: int = 500,
    embargo: int = 48,
    min_trades: int = 5,
    n_reps: int = 200,
    seed: int = 7,
    tested_combinations: int | None = None,
) -> EvaluationReport:
    grid = default_grid(strategy)
    req_embargo = min_embargo_for_grid(strategy, grid)
    if embargo < req_embargo:
        raise ValueError(f"embargo ({embargo}) must be >= max holding period ({req_embargo})")
    folds = make_folds(len(bars), train=train, test=test, embargo=embargo)
    if not folds:
        raise ValueError(
            f"not enough bars ({len(bars)}) for train={train}, test={test}, embargo={embargo}"
        )
    make_fn = make_strategy_fn(strategy)
    fres = walk_forward(bars, make_fn, grid, cfg, folds, min_trades=min_trades)
    oos_trades = [t for fr in fres for t in fr.test_trades]
    oos_bars = sum(fr.fold.test[1] - fr.fold.test[0] for fr in fres)
    oos_sum = summarize_trades(oos_trades, cfg.equity0, total_bars=oos_bars, seed=seed)
    costs = cost_sensitivity(bars, make_fn, fres, cfg, seed=seed)
    exp_5bps = next(c.expectancy_r for c in costs if c.label == "taker_5bps")
    reg = regime_split(bars, fres, cfg.equity0, seed=seed)
    bh = buy_and_hold_return_pct(bars, folds)
    cf = coin_flip_baseline(bars, strategy, folds, cfg, len(oos_trades), n_reps=n_reps, seed=seed)
    m_tested = max(len(grid), tested_combinations or len(grid))
    t_crit = adjusted_t_threshold(m_tested)
    v = evaluate_verdict(oos_sum, exp_5bps, cf.p95_r, n_combinations=m_tested)
    return EvaluationReport(
        coin=coin,
        strategy=strategy,
        interval=interval,
        total_bars=len(bars),
        oos_bars=oos_bars,
        n_folds=len(folds),
        grid_size=len(grid),
        tested_combinations=m_tested,
        t_threshold=t_crit,
        oos_summary=oos_sum,
        costs=costs,
        regimes=reg,
        buy_hold_pct=bh,
        coin_flip=cf,
        verdict=v,
    )


def render_results_markdown(
    reports: list[EvaluationReport], interval: str, train: int, test: int, embargo: int, seed: int
) -> str:
    """Render deterministic `docs/RESULTS.md` with sample sizes, CIs, baselines, and verdict."""
    lines: list[str] = [
        "# Out-of-Sample Evaluation Results",
        "",
        "Generated deterministically by `python -m sauh.cli results` "
        f"(interval=`{interval}`, train={train}, test={test}, embargo={embargo}, seed={seed}, "
        "coin-flip reps=200).",
        "",
        "## Verdict Rule (mechanical, D19)",
        "",
        "A `(coin, strategy)` pair is marked **`edge supported`** if and only if all four hold "
        "on out-of-sample (OOS) walk-forward trades:",
        "1. 95% bootstrap CI lower bound of expectancy > 0 (`n > 0`).",
        "2. `t-stat > t_crit(m)` where `t_crit(m) = max(2.0, inv_cdf(1 - 0.05 / (2m)))` "
        "(Bonferroni correction for `m` unique parameter combinations tested on that coin, D32).",
        "3. Expectancy at **5 bps** taker slippage > 0.",
        "4. Expectancy > 95th percentile of the 200-run seeded coin-flip baseline.",
        "",
        "Otherwise the verdict is **`not supported`**.",
        "",
        "## Parameter Grids (at most 36 combinations, D16)",
        "",
    ]
    for name, spec in DEFAULT_GRID_SPECS.items():
        g = default_grid(name)
        lines.append(f"- `{name}` ({len(g)} combinations): `{spec}`")

    lines += [
        "",
        "## Headline Out-of-Sample Table",
        "",
        "| Coin | Strategy | Interval | OOS n | Combos (m) | t_crit | Win rate (95% Wilson) "
        "| Expectancy R (95% boot CI) | t-stat | PF | Max DD | 5bps E[R] | Coin-flip p95 | B&H "
        "| Verdict |",
        "|---|---|---|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    any_supported = False
    for r in reports:
        s = r.oos_summary
        e5 = next(c.expectancy_r for c in r.costs if c.label == "taker_5bps")
        ci_str = (
            f"[{s.expectancy_ci[0]:+.3f}, {s.expectancy_ci[1]:+.3f}]" if s.trades > 0 else "[n/a]"
        )
        wr_str = (
            f"{s.win_rate * 100:.1f}% "
            f"[{s.win_rate_ci[0] * 100:.1f}%, {s.win_rate_ci[1] * 100:.1f}%]"
            if s.trades > 0
            else "n/a"
        )
        pf_str = "inf" if np.isinf(s.profit_factor) else f"{s.profit_factor:.2f}"
        if r.verdict == "edge supported":
            any_supported = True
        lines.append(
            f"| {r.coin} | {r.strategy} | {r.interval} | {s.trades} | {r.tested_combinations} | "
            f"{r.t_threshold:.2f} | {wr_str} | {s.expectancy_r:+.3f} {ci_str} | {s.t_stat:+.2f} | "
            f"{pf_str} | {s.max_drawdown_pct:.1f}% | {e5:+.3f} | {r.coin_flip.p95_r:+.3f} | "
            f"{r.buy_hold_pct:+.1f}% | **{r.verdict}** |"
        )

    lines += [
        "",
        "**Overall finding:** "
        + (
            "At least one `(coin, strategy)` pair passed all four mechanical gates."
            if any_supported
            else "**No strategy passed the mechanical verdict rule (`not supported` across all "
            "tested coins and strategies).** Live trading must remain disabled."
        ),
        "",
        "## Cost Sensitivity (OOS Expectancy in R, with sample size `n`)",
        "",
        "| Coin | Strategy | taker 0bps | taker 2bps | taker 5bps | taker 10bps | maker 2bps |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in reports:
        cmap = {c.label: c for c in r.costs}

        def _fmt(lbl: str, m: dict[str, CostRow] = cmap) -> str:
            c = m[lbl]
            return f"{c.expectancy_r:+.3f} (n={c.trades})"

        lines.append(
            f"| {r.coin} | {r.strategy} | {_fmt('taker_0bps')} | {_fmt('taker_2bps')} | "
            f"{_fmt('taker_5bps')} | {_fmt('taker_10bps')} | {_fmt('maker_2bps')} |"
        )

    lines += [
        "",
        "## Regime Split (24-bar causal realized volatility median, D28)",
        "",
        "| Coin | Strategy | High-vol (trending) E[R] & n | Low-vol (ranging) E[R] & n |",
        "|---|---|---|---|",
    ]
    for r in reports:
        tr, rg = r.regimes.trending, r.regimes.ranging
        lines.append(
            f"| {r.coin} | {r.strategy} | {tr.expectancy_r:+.3f}R (n={tr.trades}, "
            f"WR {tr.win_rate * 100:.1f}%) | {rg.expectancy_r:+.3f}R (n={rg.trades}, "
            f"WR {rg.win_rate * 100:.1f}%) |"
        )
    lines.append("")
    return "\n".join(lines)
