"""Single-asset, one-position, bar-based backtest engine.

Conventions (all documented because they decide results):
- A signal computed at the close of bar i is executed at the OPEN of bar i+1.
- Entry and exit slippage are adverse. Fees: taker on entry, stops, time stops and signal exits;
  maker on take profit.
- Stop and take profit inside one bar: the stop wins (pessimistic). A gap through the stop fills
  at the open, not at the stop price.
- Funding is charged for every bar in which the position exists at the bar open, using the
  bar-open price as the oracle approximation. Longs pay when the rate is positive.
- Equity is realized cash plus mark-to-market at the bar close.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

import numpy as np

from .rules import liquidation_price, maintenance_margin_rate
from .sizing import position_size
from .store import load_candles, load_funding
from .strategies import Bars, Signals
from .types import Candle, FundingPoint


@dataclass(frozen=True)
class BtConfig:
    equity0: float = 200.0
    risk_pct: float = 1.0
    taker_fee: float = 0.00045
    maker_fee: float = 0.00015
    slippage_bps: float = 2.0
    max_leverage: float = 3.0  # the leverage we SET on the account for this asset
    exchange_max_leverage: int = 20  # from `meta`; drives the maintenance margin rate
    sz_decimals: int = 3
    min_notional: float = 10.0


@dataclass
class Trade:
    side: int
    entry_i: int
    exit_i: int
    entry_px: float
    exit_px: float
    size: float
    risk_usd: float
    fees: float
    funding: float  # positive = paid
    pnl: float  # net of fees and funding
    r: float
    reason: str


@dataclass
class BtResult:
    trades: list[Trade]
    equity: np.ndarray
    bars_in_market: int
    rejected: dict[str, int] = field(default_factory=dict)


def run_backtest(bars: Bars, sig: Signals, cfg: BtConfig) -> BtResult:
    n = len(bars)
    slip = cfg.slippage_bps / 10_000.0
    mmr = maintenance_margin_rate(cfg.exchange_max_leverage)
    cash = cfg.equity0
    pos: dict | None = None
    pending = 0
    pending_dist = 0.0
    exit_flag = False
    trades: list[Trade] = []
    equity = np.empty(n)
    in_mkt = 0
    rejected: dict[str, int] = {}

    def close(i: int, px: float, reason: str, fee_rate: float) -> None:
        nonlocal cash, pos
        assert pos is not None
        gross = pos["side"] * pos["size"] * (px - pos["entry"])
        exit_fee = fee_rate * pos["size"] * px
        cash += gross - exit_fee
        fees = pos["entry_fee"] + exit_fee
        pnl = gross - fees - pos["funding"]
        trades.append(
            Trade(
                pos["side"],
                pos["entry_i"],
                i,
                pos["entry"],
                px,
                pos["size"],
                pos["risk"],
                fees,
                pos["funding"],
                pnl,
                pnl / pos["risk"],
                reason,
            )
        )
        pos = None

    for i in range(n):
        o, h, lo, c = bars.o[i], bars.h[i], bars.l[i], bars.c[i]

        if pos is not None and exit_flag:
            close(i, o * (1 - slip * pos["side"]), "signal", cfg.taker_fee)
        exit_flag = False

        if pending != 0 and pos is None:
            side = pending
            entry = o * (1 + slip * side)
            stop = entry - side * pending_dist
            res = position_size(
                cash, cfg.risk_pct, entry, stop, cfg.max_leverage, cfg.sz_decimals, cfg.min_notional
            )
            if not res.ok:
                rejected[res.reason] = rejected.get(res.reason, 0) + 1
            else:
                liq = liquidation_price(entry, side, cfg.max_leverage, mmr)
                beyond = liq is not None and (
                    (side == 1 and stop <= liq) or (side == -1 and stop >= liq)
                )
                if beyond:
                    rejected["stop_beyond_liq"] = rejected.get("stop_beyond_liq", 0) + 1
                else:
                    entry_fee = cfg.taker_fee * res.size * entry
                    cash -= entry_fee
                    tp = None
                    if sig.tp_r is not None:
                        tp = entry + side * sig.tp_r * pending_dist
                    pos = {
                        "side": side,
                        "size": res.size,
                        "entry": entry,
                        "stop": stop,
                        "tp": tp,
                        "entry_i": i,
                        "entry_fee": entry_fee,
                        "funding": 0.0,
                        "risk": res.risk_usd,
                    }
        pending = 0

        if pos is not None:
            in_mkt += 1
            pay = pos["side"] * pos["size"] * o * bars.funding[i]
            cash -= pay
            pos["funding"] += pay
            s = pos["side"]
            stop = pos["stop"]
            gap = pos["entry_i"] < i and ((s == 1 and o <= stop) or (s == -1 and o >= stop))
            hit = (s == 1 and lo <= stop) or (s == -1 and h >= stop)
            if gap:
                close(i, o * (1 - slip * s), "stop_gap", cfg.taker_fee)
            elif hit:
                close(i, stop * (1 - slip * s), "stop", cfg.taker_fee)
            elif pos["tp"] is not None and (
                (s == 1 and h >= pos["tp"]) or (s == -1 and lo <= pos["tp"])
            ):
                close(i, pos["tp"], "tp", cfg.maker_fee)
            elif sig.max_hold is not None and i - pos["entry_i"] >= sig.max_hold:
                close(i, c * (1 - slip * s), "time", cfg.taker_fee)

        if pos is not None:
            if (pos["side"] == 1 and sig.exit_long[i]) or (pos["side"] == -1 and sig.exit_short[i]):
                exit_flag = True
        elif sig.side[i] != 0 and i + 1 < n:
            pending = int(sig.side[i])
            pending_dist = float(sig.stop_dist[i])

        if i == n - 1 and pos is not None:
            close(i, c * (1 - slip * pos["side"]), "eof", cfg.taker_fee)

        mtm = 0.0 if pos is None else pos["side"] * pos["size"] * (c - pos["entry"])
        equity[i] = cash + mtm

    return BtResult(trades, equity, in_mkt, rejected)


def bars_from_candles(candles: list[Candle], funding: list[FundingPoint]) -> Bars:
    """Build `Bars` and per-bar funding sum via `numpy.searchsorted`.

    A funding point at timestamp `t` belongs to the bar whose `[open, close_t]` contains `t`
    (inclusive on both ends). Funding outside all bars is ignored.
    """
    n = len(candles)
    if n == 0:
        empty_i = np.empty(0, dtype=np.int64)
        empty_f = np.empty(0, dtype=np.float64)
        return Bars(empty_i, empty_f, empty_f, empty_f, empty_f, empty_f)

    t = np.array([c.t for c in candles], dtype=np.int64)
    close_t = np.array([c.close_t for c in candles], dtype=np.int64)
    o = np.array([c.open for c in candles], dtype=np.float64)
    h = np.array([c.high for c in candles], dtype=np.float64)
    lo = np.array([c.low for c in candles], dtype=np.float64)
    c = np.array([c.close for c in candles], dtype=np.float64)

    bar_funding = np.zeros(n, dtype=np.float64)
    if funding:
        pts = sorted(funding, key=lambda p: p.time)
        f_times = np.array([p.time for p in pts], dtype=np.int64)
        f_rates = np.array([p.rate for p in pts], dtype=np.float64)
        csum = np.concatenate(([0.0], np.cumsum(f_rates)))
        idx_lo = np.searchsorted(f_times, t, side="left")
        idx_hi = np.searchsorted(f_times, close_t, side="right")
        bar_funding = csum[idx_hi] - csum[idx_lo]

    return Bars(t=t, o=o, h=h, l=lo, c=c, funding=bar_funding)


def bars_from_db(
    con: sqlite3.Connection,
    coin: str,
    interval: str,
    start: int | None = None,
    end: int | None = None,
) -> Bars:
    """Load closed candles and funding for `(coin, interval)` from SQLite into `Bars`."""
    candles = load_candles(con, coin, interval, start=start, end=end)
    funding = load_funding(con, coin)
    return bars_from_candles(candles, funding)
