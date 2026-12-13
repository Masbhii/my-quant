"""Signal generators. Everything is computed at bar close; the engine trades the NEXT open."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import numpy as np

from .indicators import atr, donchian_high, donchian_low, ema, rsi


@dataclass(frozen=True)
class Bars:
    t: np.ndarray  # open time ms
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    funding: np.ndarray  # sum of hourly funding rates whose timestamp falls inside each bar

    def __len__(self) -> int:
        return len(self.t)

    def slice(self, a: int, b: int) -> Bars:
        return Bars(
            self.t[a:b], self.o[a:b], self.h[a:b], self.l[a:b], self.c[a:b], self.funding[a:b]
        )


@dataclass(frozen=True)
class Signals:
    side: np.ndarray  # +1 enter long, -1 enter short, 0 nothing (acted on at the next open)
    stop_dist: np.ndarray  # absolute price distance of the stop, valid where side != 0
    exit_long: np.ndarray  # bool: close a long at the next open
    exit_short: np.ndarray
    max_hold: int | None = None
    tp_r: float | None = None

    def slice(self, a: int, b: int) -> Signals:
        return Signals(
            self.side[a:b],
            self.stop_dist[a:b],
            self.exit_long[a:b],
            self.exit_short[a:b],
            self.max_hold,
            self.tp_r,
        )


def donchian_breakout(
    bars: Bars, entry_n: int = 20, exit_n: int = 10, atr_n: int = 14, atr_mult: float = 2.0
) -> Signals:
    """Trend following: buy a close above the prior N-bar high, sell a close below the low.

    Low win rate, large winners. Stop = atr_mult * ATR. Exit on the opposite exit_n channel.
    """
    hi, lo = donchian_high(bars.h, entry_n), donchian_low(bars.l, entry_n)
    xl, xs = donchian_low(bars.l, exit_n), donchian_high(bars.h, exit_n)
    a = atr(bars.h, bars.l, bars.c, atr_n)
    ok = ~np.isnan(a) & ~np.isnan(hi)
    long_ = ok & (bars.c > hi)
    short_ = ok & (bars.c < lo)
    side = np.where(long_, 1, np.where(short_, -1, 0)).astype(np.int8)
    stop = np.where(side != 0, atr_mult * np.nan_to_num(a), 0.0)
    return Signals(
        side,
        stop,
        np.nan_to_num(xl, nan=-np.inf) > bars.c,
        bars.c > np.nan_to_num(xs, nan=np.inf),
    )


def rsi_reversion(
    bars: Bars,
    rsi_n: int = 14,
    oversold: float = 30.0,
    overbought: float = 70.0,
    trend_n: int = 200,
    atr_n: int = 14,
    atr_mult: float = 2.0,
    max_hold: int = 24,
) -> Signals:
    """Mean reversion WITH the higher-timeframe trend: buy dips above EMA(trend_n), sell rips below.

    Higher win rate, small winners, occasional large loser: fees and slippage decide it.
    """
    r = rsi(bars.c, rsi_n)
    tr = ema(bars.c, trend_n)
    a = atr(bars.h, bars.l, bars.c, atr_n)
    ok = ~np.isnan(r) & ~np.isnan(tr) & ~np.isnan(a)
    long_ = ok & (r < oversold) & (bars.c > tr)
    short_ = ok & (r > overbought) & (bars.c < tr)
    side = np.where(long_, 1, np.where(short_, -1, 0)).astype(np.int8)
    stop = np.where(side != 0, atr_mult * np.nan_to_num(a), 0.0)
    r0 = np.nan_to_num(r, nan=50.0)
    return Signals(side, stop, r0 > 50.0, r0 < 50.0, max_hold=max_hold)


STRATEGIES: dict[str, Callable[..., Signals]] = {
    "donchian": donchian_breakout,
    "rsi_reversion": rsi_reversion,
}


def param_grid(spec: dict[str, list[Any]]) -> Iterator[dict[str, Any]]:
    keys = sorted(spec)
    for combo in itertools.product(*(spec[k] for k in keys)):
        yield dict(zip(keys, combo, strict=True))


def apply_h1_funding_filter(
    bars: Bars, sig: Signals, sum_bars: int = 6, roll_bars: int = 540
) -> tuple[Signals, dict[str, float]]:
    """Pre-registered H1 causal symmetric relative funding filter (docs/PREREG_4H.md).

    Uses only funding with timestamp <= bar.close_t (already aligned in `bars.funding`, D2).
    - `funding_24h[i]` = sum of `bars.funding[i - sum_bars + 1 : i + 1]` (6 bars of 4h = 24h).
    - Causal rolling quartiles `q25[i]`, `q75[i]` over trailing `roll_bars` (540 bars = 90d).
    - LONG allowed iff `funding_24h[i] < q75[i]`; SHORT allowed iff `funding_24h[i] > q25[i]`.
    Returns `(filtered_signals, filter_stats)`.
    """
    n = len(bars)
    f24 = np.full(n, np.nan, dtype=np.float64)
    if n >= sum_bars:
        csum = np.concatenate(([0.0], np.cumsum(bars.funding)))
        f24[sum_bars - 1 :] = csum[sum_bars:] - csum[:-sum_bars]

    q25 = np.full(n, np.nan, dtype=np.float64)
    q75 = np.full(n, np.nan, dtype=np.float64)
    start = sum_bars - 1 + roll_bars - 1
    for i in range(start, n):
        win = f24[i - roll_bars + 1 : i + 1]
        q25[i] = float(np.quantile(win, 0.25))
        q75[i] = float(np.quantile(win, 0.75))

    allow_long = ~np.isnan(q75) & (f24 < q75)
    allow_short = ~np.isnan(q25) & (f24 > q25)

    orig_side = sig.side
    new_side = np.where(
        (orig_side == 1) & allow_long,
        1,
        np.where((orig_side == -1) & allow_short, -1, 0),
    ).astype(np.int8)
    new_stop = np.where(new_side != 0, sig.stop_dist, 0.0)

    # Filter stats measured only on post-warmup bars where the filter is active
    valid = ~np.isnan(q75)
    base_all = int((orig_side[valid] != 0).sum())
    kept_all = int((new_side[valid] != 0).sum())
    base_l = int((orig_side[valid] == 1).sum())
    kept_l = int((new_side[valid] == 1).sum())
    base_s = int((orig_side[valid] == -1).sum())
    kept_s = int((new_side[valid] == -1).sum())
    stats = {
        "baseline_entries": float(base_all),
        "kept_entries": float(kept_all),
        "filtered_pct": (1.0 - kept_all / base_all) * 100.0 if base_all > 0 else 0.0,
        "long_filtered_pct": (1.0 - kept_l / base_l) * 100.0 if base_l > 0 else 0.0,
        "short_filtered_pct": (1.0 - kept_s / base_s) * 100.0 if base_s > 0 else 0.0,
    }
    return (
        Signals(
            new_side,
            new_stop,
            sig.exit_long,
            sig.exit_short,
            max_hold=sig.max_hold,
            tp_r=sig.tp_r,
        ),
        stats,
    )
