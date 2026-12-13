"""Multi-asset market-neutral cross-sectional backtest engine (research milestone 2, D33).

Kept separate from `sauh/backtest.py` so the single-asset engine (D1) remains untouched.
Conventions (pre-registered in `docs/PREREG_XS.md`):
- All coins are inner-joined on common timestamps (`align_bars`).
- Rebalance signals are computed at the close of bar `i` (prior to Monday 00:00 UTC) and
  executed at the OPEN of bar `i + 1` (Monday 00:00 UTC, D2 no-lookahead).
- Taker fee and adverse slippage are charged strictly on actual traded size delta `|q_new - q_old|`.
- Real funding is charged at every bar open across all open legs (`q * open * funding`, D17).
- Equity conservation: `equity[-1] - equity0 == gross_pnl - fees - slippage - funding`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np

from .metrics import bootstrap_mean_ci, max_drawdown_pct, t_stat
from .rules import floor_size
from .strategies import Bars


@dataclass(frozen=True)
class AlignedPanel:
    coins: tuple[str, ...]
    t: np.ndarray  # (T,) int64 common open timestamps ms
    o: np.ndarray  # (C, T) float64
    c: np.ndarray  # (C, T) float64
    funding: np.ndarray  # (C, T) float64

    @property
    def n_coins(self) -> int:
        return len(self.coins)

    @property
    def n_bars(self) -> int:
        return len(self.t)

    def slice(self, a: int, b: int) -> AlignedPanel:
        return AlignedPanel(
            coins=self.coins,
            t=self.t[a:b],
            o=self.o[:, a:b],
            c=self.c[:, a:b],
            funding=self.funding[:, a:b],
        )


def align_bars(bars_by_coin: dict[str, Bars], coins: tuple[str, ...]) -> AlignedPanel:
    """Inner-join multiple coins on exact common open timestamps (sorted ascending)."""
    if not coins:
        raise ValueError("coins must be non-empty")
    common = bars_by_coin[coins[0]].t
    for coin in coins[1:]:
        common = np.intersect1d(common, bars_by_coin[coin].t, assume_unique=True)
    common = np.sort(common)
    n_c, n_t = len(coins), len(common)
    o = np.empty((n_c, n_t), dtype=np.float64)
    c = np.empty((n_c, n_t), dtype=np.float64)
    f = np.empty((n_c, n_t), dtype=np.float64)
    for ci, coin in enumerate(coins):
        b = bars_by_coin[coin]
        idx = np.searchsorted(b.t, common)
        o[ci] = b.o[idx]
        c[ci] = b.c[idx]
        f[ci] = b.funding[idx]
    return AlignedPanel(coins=coins, t=common, o=o, c=c, funding=f)


def monday_rebalance_mask(times_ms: np.ndarray) -> np.ndarray:
    """Boolean mask True on bars whose open timestamp is Monday 00:00 UTC."""
    out = np.zeros(len(times_ms), dtype=bool)
    for i, ms in enumerate(times_ms):
        dt = datetime.fromtimestamp(int(ms) / 1000, UTC)
        if dt.weekday() == 0 and dt.hour == 0 and dt.minute == 0:
            out[i] = True
    return out


def compute_xs_targets(
    panel: AlignedPanel,
    lookback_bars: int,
    direction: int = 1,
    rebal_mask: np.ndarray | None = None,
    top_k: int = 1,
) -> np.ndarray:
    """Compute target weights `(C, T)` summing to `+0.5` long and `-0.5` short at bar `i` OPEN.

    Strictly causal (D2): bar `i` open ranking uses `close[i - 1] / close[i - 1 - L] - 1`.
    `direction = +1` for momentum (long top-K, short bottom-K); `-1` for reversal.
    """
    if direction not in (1, -1):
        raise ValueError("direction must be +1 (momentum) or -1 (reversal)")
    if lookback_bars <= 0:
        raise ValueError("lookback_bars must be positive")
    n_c, n_t = panel.n_coins, panel.n_bars
    if top_k < 1 or 2 * top_k > n_c:
        raise ValueError(f"need 1 <= top_k <= n_coins // 2; got top_k={top_k}, n_coins={n_c}")
    mask = monday_rebalance_mask(panel.t) if rebal_mask is None else rebal_mask
    weights = np.full((n_c, n_t), np.nan, dtype=np.float64)
    leg_w = 0.5 / top_k

    for i in range(lookback_bars + 1, n_t):
        if not mask[i]:
            continue
        sig_i = i - 1  # previous bar close (strictly causal)
        ret = panel.c[:, sig_i] / panel.c[:, sig_i - lookback_bars] - 1.0
        # Stable argsort (deterministic tie-break by coin order)
        order = np.argsort(ret, kind="stable")
        lo_idx = order[:top_k]
        hi_idx = order[-top_k:]
        w = np.zeros(n_c, dtype=np.float64)
        if direction == 1:
            w[hi_idx] = leg_w
            w[lo_idx] = -leg_w
        else:
            w[lo_idx] = leg_w
            w[hi_idx] = -leg_w
        weights[:, i] = w
    return weights


@dataclass(frozen=True)
class XsConfig:
    equity0: float = 200.0
    gross_leverage: float = 1.0  # 0.5x long + 0.5x short = 1.0x gross
    fee_rate: float = 0.00045
    slippage_bps: float = 2.0
    sz_decimals: tuple[int, ...] = (5, 4, 2, 2)
    min_notional: float = 10.0


@dataclass(frozen=True)
class XsResult:
    equity: np.ndarray
    period_returns_pct: np.ndarray  # net % return per rebalance period
    gross_pnl: float
    total_fees: float
    total_slippage: float
    total_funding: float
    total_turnover_usd: float
    rebalances: int


def run_xs_backtest(panel: AlignedPanel, target_weights: np.ndarray, cfg: XsConfig) -> XsResult:
    """Run market-neutral cross-sectional backtest with exact turnover and bar-by-bar funding."""
    n_c, n_t = panel.n_coins, panel.n_bars
    slip = cfg.slippage_bps / 10_000.0
    pos = np.zeros(n_c, dtype=np.float64)
    eq = cfg.equity0
    equity = np.empty(n_t, dtype=np.float64)

    gross_pnl = 0.0
    total_fees = 0.0
    total_slippage = 0.0
    total_funding = 0.0
    total_turnover = 0.0
    rebalances = 0
    period_start_eq: float | None = None
    period_rets: list[float] = []

    for i in range(n_t):
        o = panel.o[:, i]
        c = panel.c[:, i]

        # 1. Overnight/inter-bar gap PnL on existing positions from prev close to this open
        if i > 0 and np.any(pos != 0.0):
            gap_pnl = float(np.dot(pos, o - panel.c[:, i - 1]))
            eq += gap_pnl
            gross_pnl += gap_pnl

        # 2. Rebalance at bar `i` open if target_weights[:, i] is defined
        if not np.isnan(target_weights[0, i]):
            if period_start_eq is not None and period_start_eq > 0:
                period_rets.append((eq / period_start_eq - 1.0) * 100.0)
            period_start_eq = eq
            rebalances += 1

            w = target_weights[:, i]
            new_pos = np.zeros(n_c, dtype=np.float64)
            if eq > 0:
                for ci in range(n_c):
                    if w[ci] == 0.0:
                        continue
                    target_ntl = abs(w[ci]) * eq * cfg.gross_leverage
                    if target_ntl < cfg.min_notional:
                        continue
                    raw_sz = target_ntl / o[ci]
                    sz = floor_size(raw_sz, cfg.sz_decimals[ci])
                    if sz * o[ci] >= cfg.min_notional:
                        new_pos[ci] = sz if w[ci] > 0 else -sz

            dq = new_pos - pos
            for ci in range(n_c):
                if dq[ci] == 0.0:
                    continue
                side = 1.0 if dq[ci] > 0 else -1.0
                px_exec = o[ci] * (1.0 + slip * side)
                slip_cost = abs(dq[ci]) * o[ci] * slip
                fee_cost = abs(dq[ci]) * px_exec * cfg.fee_rate
                eq -= slip_cost + fee_cost
                total_slippage += slip_cost
                total_fees += fee_cost
                total_turnover += abs(dq[ci]) * o[ci]
            pos = new_pos

        # 3. Funding at bar `i` open across all active positions (D17)
        if np.any(pos != 0.0):
            fund_pay = float(np.dot(pos * o, panel.funding[:, i]))
            eq -= fund_pay
            total_funding += fund_pay

        # 4. Intraday bar PnL from open to close
        if np.any(pos != 0.0):
            bar_pnl = float(np.dot(pos, c - o))
            eq += bar_pnl
            gross_pnl += bar_pnl

        equity[i] = eq

    # Final partial period return at end of sample
    if period_start_eq is not None and period_start_eq > 0 and n_t > 0:
        period_rets.append((eq / period_start_eq - 1.0) * 100.0)

    return XsResult(
        equity=equity,
        period_returns_pct=np.array(period_rets, dtype=np.float64),
        gross_pnl=gross_pnl,
        total_fees=total_fees,
        total_slippage=total_slippage,
        total_funding=total_funding,
        total_turnover_usd=total_turnover,
        rebalances=rebalances,
    )


@dataclass(frozen=True)
class XsSummary:
    periods: int
    mean_ret_pct: float
    se_ret_pct: float
    ci_lo_pct: float
    ci_hi_pct: float
    t_stat: float
    win_rate: float
    max_drawdown_pct: float
    total_return_pct: float
    fees_usd: float
    slippage_usd: float
    funding_usd: float
    avg_turnover_x: float


def summarize_xs(res: XsResult, equity0: float, seed: int = 7) -> XsSummary:
    r = res.period_returns_pct
    n = len(r)
    mean = float(r.mean()) if n else 0.0
    sd = float(r.std(ddof=1)) if n >= 2 else 0.0
    se = sd / math.sqrt(n) if n >= 2 else 0.0
    ci_lo, ci_hi = bootstrap_mean_ci(r, n_boot=2000, seed=seed, alpha=0.05)
    t_val = t_stat(r)
    wr = float((r > 0).sum() / n) if n else 0.0
    final_eq = float(res.equity[-1]) if len(res.equity) else equity0
    avg_to = (
        res.total_turnover_usd / (res.rebalances * equity0)
        if res.rebalances > 0 and equity0 > 0
        else 0.0
    )
    return XsSummary(
        periods=n,
        mean_ret_pct=mean,
        se_ret_pct=se,
        ci_lo_pct=ci_lo,
        ci_hi_pct=ci_hi,
        t_stat=t_val,
        win_rate=wr,
        max_drawdown_pct=max_drawdown_pct(res.equity),
        total_return_pct=(final_eq / equity0 - 1.0) * 100.0,
        fees_usd=res.total_fees,
        slippage_usd=res.total_slippage,
        funding_usd=res.total_funding,
        avg_turnover_x=avg_to,
    )


def random_pair_baseline(
    panel: AlignedPanel,
    lookback_bars: int,
    cfg: XsConfig,
    *,
    n_reps: int = 200,
    seed: int = 7,
    top_k: int = 1,
) -> tuple[float, float]:
    """200-run seeded random-basket baseline (random K Long + K distinct Short every Monday)."""
    mask = monday_rebalance_mask(panel.t)
    rebal_idx = np.where(mask)[0]
    rebal_idx = rebal_idx[rebal_idx >= lookback_bars + 1]
    n_c, n_t = panel.n_coins, panel.n_bars
    if top_k < 1 or 2 * top_k > n_c:
        raise ValueError(f"need 1 <= top_k <= n_coins // 2; got top_k={top_k}, n_coins={n_c}")
    leg_w = 0.5 / top_k
    rng = np.random.default_rng(seed)
    means = np.empty(n_reps, dtype=np.float64)

    for rep in range(n_reps):
        weights = np.full((n_c, n_t), np.nan, dtype=np.float64)
        for idx in rebal_idx:
            picked = rng.choice(n_c, size=2 * top_k, replace=False)
            w = np.zeros(n_c, dtype=np.float64)
            w[picked[:top_k]] = leg_w
            w[picked[top_k:]] = -leg_w
            weights[:, int(idx)] = w
        res = run_xs_backtest(panel, weights, cfg)
        means[rep] = float(res.period_returns_pct.mean()) if len(res.period_returns_pct) else 0.0

    return (float(np.median(means)), float(np.quantile(means, 0.95)))


def equal_weight_bh_return_pct(panel: AlignedPanel, start_bar: int = 0) -> float:
    if panel.n_bars <= start_bar:
        return 0.0
    rets = panel.c[:, -1] / panel.o[:, start_bar] - 1.0
    return float(np.mean(rets) * 100.0)
