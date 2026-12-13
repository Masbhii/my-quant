"""Walk-forward evaluation: choose parameters on train only, judge them on the next window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from .backtest import BtConfig, Trade, run_backtest
from .strategies import Bars, Signals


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
