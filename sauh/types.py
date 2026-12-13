"""Plain data types shared by the data, backtest and execution layers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Candle:
    """One closed OHLCV bar. `t` is the open time and `close_t` the close time, both in ms."""

    coin: str
    interval: str
    t: int
    close_t: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    trades: int


@dataclass(frozen=True, slots=True)
class FundingPoint:
    """One hourly funding observation. `rate` is the fraction paid for that hour."""

    coin: str
    time: int
    rate: float
    premium: float


@dataclass(frozen=True, slots=True)
class AssetMeta:
    name: str
    sz_decimals: int
    max_leverage: int
    only_isolated: bool = False
    margin_table_id: int = 0
