"""Honest statistics: every headline number carries an uncertainty estimate."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from statistics import NormalDist

import numpy as np

from .backtest import BtResult, Trade


def wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 1.0)
    p = wins / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def bootstrap_mean_ci(
    x: np.ndarray, n_boot: int = 2000, seed: int = 7, alpha: float = 0.05
) -> tuple[float, float]:
    if len(x) == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(x), size=(n_boot, len(x)))
    means = x[idx].mean(axis=1)
    return (float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2)))


def max_drawdown_pct(equity: np.ndarray) -> float:
    if len(equity) == 0:
        return 0.0
    peak = np.maximum.accumulate(equity)
    return float(((peak - equity) / peak).max() * 100.0)


def longest_losing_streak(trades: list[Trade]) -> int:
    best = cur = 0
    for t in trades:
        cur = cur + 1 if t.pnl < 0 else 0
        best = max(best, cur)
    return best


def t_stat(x: np.ndarray) -> float:
    if len(x) < 2:
        return 0.0
    sd = x.std(ddof=1)
    return 0.0 if sd == 0 else float(x.mean() / (sd / math.sqrt(len(x))))


@dataclass
class Summary:
    trades: int
    win_rate: float
    win_rate_ci: tuple[float, float]
    expectancy_r: float
    expectancy_ci: tuple[float, float]
    t_stat: float
    profit_factor: float
    max_drawdown_pct: float
    total_return_pct: float
    exposure_pct: float
    fees_usd: float
    funding_usd: float
    losing_streak: int

    def as_dict(self) -> dict:
        return asdict(self)


def summarize(res: BtResult, equity0: float) -> Summary:
    tr = res.trades
    r = np.array([t.r for t in tr], dtype=float)
    pnl = np.array([t.pnl for t in tr], dtype=float)
    wins = int((pnl > 0).sum())
    gp, gl = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    pf = float("inf") if gl == 0 and gp > 0 else (float(gp / gl) if gl > 0 else 0.0)
    final = float(res.equity[-1]) if len(res.equity) else equity0
    return Summary(
        trades=len(tr),
        win_rate=wins / len(tr) if tr else 0.0,
        win_rate_ci=wilson_interval(wins, len(tr)),
        expectancy_r=float(r.mean()) if len(r) else 0.0,
        expectancy_ci=bootstrap_mean_ci(r),
        t_stat=t_stat(r),
        profit_factor=pf,
        max_drawdown_pct=max_drawdown_pct(res.equity),
        total_return_pct=(final / equity0 - 1) * 100.0,
        exposure_pct=res.bars_in_market / len(res.equity) * 100.0 if len(res.equity) else 0.0,
        fees_usd=float(sum(t.fees for t in tr)),
        funding_usd=float(sum(t.funding for t in tr)),
        losing_streak=longest_losing_streak(tr),
    )


def summarize_trades(
    trades: list[Trade], equity0: float, total_bars: int = 0, seed: int = 7
) -> Summary:
    """Summarize a list of trades (e.g. stitched OOS folds or a regime subset)."""
    r = np.array([t.r for t in trades], dtype=float)
    pnl = np.array([t.pnl for t in trades], dtype=float)
    wins = int((pnl > 0).sum())
    gp, gl = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    pf = float("inf") if gl == 0 and gp > 0 else (float(gp / gl) if gl > 0 else 0.0)
    eq = np.concatenate(([equity0], equity0 + np.cumsum(pnl))) if len(pnl) else np.array([equity0])
    bars_in = sum(max(1, t.exit_i - t.entry_i + 1) for t in trades)
    return Summary(
        trades=len(trades),
        win_rate=wins / len(trades) if trades else 0.0,
        win_rate_ci=wilson_interval(wins, len(trades)),
        expectancy_r=float(r.mean()) if len(r) else 0.0,
        expectancy_ci=bootstrap_mean_ci(r, seed=seed),
        t_stat=t_stat(r),
        profit_factor=pf,
        max_drawdown_pct=max_drawdown_pct(eq),
        total_return_pct=(float(eq[-1]) / equity0 - 1) * 100.0,
        exposure_pct=(bars_in / total_bars * 100.0) if total_bars > 0 else 0.0,
        fees_usd=float(sum(t.fees for t in trades)),
        funding_usd=float(sum(t.funding for t in trades)),
        losing_streak=longest_losing_streak(trades),
    )


def adjusted_t_threshold(n_combinations: int, alpha: float = 0.05) -> float:
    """Bonferroni-adjusted critical t-threshold for multiple testing across `n_combinations` (D32).

    At m = 1 returns 2.0 (preserving the Phase 4 baseline); for m > 1 raises the threshold via
    NormalDist().inv_cdf(1 - alpha / (2 * m)) so p-hacking requires proportionally stronger proof.
    """
    m = max(1, int(n_combinations))
    z = NormalDist().inv_cdf(1.0 - alpha / (2.0 * m))
    return max(2.0, float(z))


def evaluate_verdict(
    summary: Summary,
    expectancy_at_5bps: float,
    coin_flip_p95: float,
    n_combinations: int = 1,
) -> str:
    """Mechanical Phase 4 verdict rule (D19) with Bonferroni multiple-testing correction (D32)."""
    ci_lo = summary.expectancy_ci[0]
    t_crit = adjusted_t_threshold(n_combinations)
    passed = (
        summary.trades > 0
        and math.isfinite(ci_lo)
        and ci_lo > 0.0
        and summary.t_stat > t_crit
        and math.isfinite(expectancy_at_5bps)
        and expectancy_at_5bps > 0.0
        and math.isfinite(coin_flip_p95)
        and summary.expectancy_r > coin_flip_p95
    )
    return "edge supported" if passed else "not supported"
