"""Tests for pre-registered H1 causal relative funding filter and 4h Unseen/Overlap split."""

from __future__ import annotations

import numpy as np

from sauh.strategies import apply_h1_funding_filter, donchian_breakout
from scripts.eval_4h import UNSEEN_CUTOFF_MS, split_index_for_cutoff

from .helpers import make_bars, make_sig


def test_h1_funding_filter_is_strictly_causal_no_lookahead() -> None:
    rng = np.random.default_rng(17)
    n = 400
    c = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.015, n)))
    f = 0.00005 + rng.normal(0.0, 0.00003, n)
    bars = make_bars(list(zip(c, c * 1.006, c * 0.994, c, strict=True)), funding=f)
    full_sig = donchian_breakout(bars, entry_n=10, exit_n=5)
    full_h1, _ = apply_h1_funding_filter(bars, full_sig, sum_bars=6, roll_bars=60)

    for k in (120, 200, 310):
        part_bars = bars.slice(0, k)
        part_sig = donchian_breakout(part_bars, entry_n=10, exit_n=5)
        part_h1, _ = apply_h1_funding_filter(part_bars, part_sig, sum_bars=6, roll_bars=60)
        assert np.array_equal(full_h1.side[:k], part_h1.side)
        assert np.allclose(full_h1.stop_dist[:k], part_h1.stop_dist)


def test_h1_funding_filter_is_symmetric_under_positive_baseline_funding() -> None:
    """With positive mean funding (+0.00005/bar), q25/q75 filters ~25% of longs AND ~25% of shorts
    (eliminating the short-only bias of a naive `funding <= 0` rule).
    """
    rng = np.random.default_rng(7)
    n = 2000
    c = np.full(n, 100.0)
    # Positive-mean funding (like Hyperliquid's +0.00125%/h baseline)
    f = 0.00005 + rng.normal(0.0, 0.00001, n)
    bars = make_bars(list(zip(c, c + 1.0, c - 1.0, c, strict=True)), funding=f)

    entries = {i: (1 if i % 2 == 0 else -1, 2.0) for i in range(n)}
    sig = make_sig(n, entries=entries)
    h1_sig, stats = apply_h1_funding_filter(bars, sig, sum_bars=6, roll_bars=200)

    # Warm-up bars must have zero entries
    assert np.all(h1_sig.side[: 6 - 1 + 200 - 1] == 0)
    # Both longs and shorts filtered near ~25% (symmetric, not 95% longs / 0% shorts!)
    assert 15.0 <= stats["long_filtered_pct"] <= 35.0
    assert 15.0 <= stats["short_filtered_pct"] <= 35.0
    assert 15.0 <= stats["filtered_pct"] <= 35.0


def test_unseen_overlap_split_index() -> None:
    step = 4 * 3_600_000
    t0 = UNSEEN_CUTOFF_MS - 3 * step
    bars = make_bars([(100, 101, 99, 100)] * 6, t0=t0, step=step)
    idx = split_index_for_cutoff(bars, UNSEEN_CUTOFF_MS)
    assert idx == 3
    assert int(bars.t[idx - 1]) < UNSEEN_CUTOFF_MS <= int(bars.t[idx])
