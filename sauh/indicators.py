"""Causal indicators on numpy arrays. Value at index i uses data up to and including i only."""

from __future__ import annotations

import numpy as np


def ema(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = x[:n].mean()
    a = 2.0 / (n + 1)
    for i in range(n, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def true_range(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> np.ndarray:  # noqa: E741
    tr = np.empty(len(h))
    tr[0] = h[0] - l[0]
    pc = c[:-1]
    tr[1:] = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - pc), np.abs(l[1:] - pc)))
    return tr


def atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 14) -> np.ndarray:  # noqa: E741
    """Wilder ATR: seeded with the mean of the first n true ranges."""
    tr = true_range(h, l, c)
    out = np.full(len(tr), np.nan)
    if len(tr) < n:
        return out
    out[n - 1] = tr[:n].mean()
    for i in range(n, len(tr)):
        out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


def rsi(c: np.ndarray, n: int = 14) -> np.ndarray:
    """Wilder RSI. Flat series gives 50; only gains gives 100."""
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    d = np.diff(c)
    gain = np.maximum(d, 0.0)
    loss = np.maximum(-d, 0.0)
    ag, al = gain[:n].mean(), loss[:n].mean()

    def val(g: float, lo: float) -> float:
        if g == 0 and lo == 0:
            return 50.0
        if lo == 0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + g / lo)

    out[n] = val(ag, al)
    for i in range(n + 1, len(c)):
        ag = (ag * (n - 1) + gain[i - 1]) / n
        al = (al * (n - 1) + loss[i - 1]) / n
        out[i] = val(ag, al)
    return out


def donchian_high(h: np.ndarray, n: int) -> np.ndarray:
    """Highest high of the PREVIOUS n bars (excludes the current bar, so a breakout is possible)."""
    out = np.full(len(h), np.nan)
    for i in range(n, len(h)):
        out[i] = h[i - n : i].max()
    return out


def donchian_low(l: np.ndarray, n: int) -> np.ndarray:  # noqa: E741
    out = np.full(len(l), np.nan)
    for i in range(n, len(l)):
        out[i] = l[i - n : i].min()
    return out
