import numpy as np

from sauh.strategies import Bars, Signals


def make_bars(rows, funding=None, t0=0, step=3_600_000):
    """rows: list of (o, h, l, c)."""
    a = np.array(rows, dtype=float)
    n = len(a)
    f = np.zeros(n) if funding is None else np.array(funding, dtype=float)
    return Bars(t0 + step * np.arange(n), a[:, 0], a[:, 1], a[:, 2], a[:, 3], f)


def make_sig(n, entries=None, exits_long=(), exits_short=(), max_hold=None, tp_r=None):
    """entries: {bar_index: (side, stop_dist)}"""
    side = np.zeros(n, dtype=np.int8)
    dist = np.zeros(n)
    for i, (s, d) in (entries or {}).items():
        side[i], dist[i] = s, d
    xl = np.zeros(n, dtype=bool)
    xs = np.zeros(n, dtype=bool)
    for i in exits_long:
        xl[i] = True
    for i in exits_short:
        xs[i] = True
    return Signals(side, dist, xl, xs, max_hold, tp_r)
