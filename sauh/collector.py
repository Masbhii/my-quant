"""Idempotent candle and funding collector backed by SQLite and a rate-limited InfoClient.

Still-forming candles (`close_t >= now_ms`) are always dropped so the store holds only closed bars
and strategies never see an incomplete candle.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass

from .hl_info import HOUR_MS, INTERVAL_MS, InfoClient, RateLimiter
from .store import (
    earliest_funding_time,
    find_gaps,
    latest_funding_time,
    latest_time,
    load_candles,
    upsert_candles,
    upsert_funding,
)
from .types import Candle

IP_RATE_LIMIT_PER_MIN = 1200.0
DEFAULT_WEIGHT_PER_MIN = 500.0  # D15: stay strictly below half of the 1200/min IP budget
DEFAULT_FUNDING_DAYS = 210  # covers the full 5,000-bar 1h history (~208.3 days)


def _now_ms() -> int:
    return int(time.time() * 1000)


def drop_forming(candles: list[Candle], now_ms: int) -> list[Candle]:
    """Keep only strictly closed bars (`close_t < now_ms`)."""
    return [c for c in candles if c.close_t < now_ms]


def backfill(
    con: sqlite3.Connection,
    client: InfoClient,
    coin: str,
    interval: str,
    now_ms: int | None = None,
) -> int:
    """Fetch the full 5,000-bar server cap for (coin, interval), dropping any forming bar."""
    if interval not in INTERVAL_MS:
        raise ValueError(f"unknown interval: {interval}")
    now = _now_ms() if now_ms is None else now_ms
    closed = drop_forming(client.candles(coin, interval, 0, now), now)
    if not closed:
        return 0
    return upsert_candles(con, closed)


def update(
    con: sqlite3.Connection,
    client: InfoClient,
    coin: str,
    interval: str,
    now_ms: int | None = None,
) -> int:
    """Incrementally update (coin, interval) from `latest_time`, or backfill if empty."""
    if interval not in INTERVAL_MS:
        raise ValueError(f"unknown interval: {interval}")
    now = _now_ms() if now_ms is None else now_ms
    last = latest_time(con, coin, interval)
    if last is None:
        return backfill(con, client, coin, interval, now_ms=now)
    step = INTERVAL_MS[interval]
    if now <= last + step:
        return 0
    closed = drop_forming(client.candles(coin, interval, last, now), now)
    if not closed:
        return 0
    return upsert_candles(con, closed)


def backfill_funding(
    con: sqlite3.Connection,
    client: InfoClient,
    coin: str,
    start_ms: int | None = None,
    end_ms: int | None = None,
    now_ms: int | None = None,
    default_days: int = DEFAULT_FUNDING_DAYS,
    backfill_earlier: bool = False,
) -> int:
    """Paginated funding collection. Resumes from latest stored funding time if start_ms is None.

    When `backfill_earlier=True` and `now - default_days` precedes the earliest stored funding row,
    also fetches `[now - default_days, earliest_stored - 1]` so deeper history (e.g. 850d for 4h)
    can be backfilled into an existing DB idempotently.
    """
    now = _now_ms() if now_ms is None else now_ms
    end = now if end_ms is None else end_ms
    total = 0

    if start_ms is not None:
        if start_ms >= end:
            return 0
        pts = client.funding(coin, start_ms, end)
        return upsert_funding(con, pts) if pts else 0

    desired_start = now - default_days * 24 * HOUR_MS
    earliest = earliest_funding_time(con, coin)
    if backfill_earlier and earliest is not None and desired_start < earliest - 2 * HOUR_MS:
        older = client.funding(coin, desired_start, earliest - 1)
        if older:
            total += upsert_funding(con, older)

    last = latest_funding_time(con, coin)
    start = last + 1 if last is not None else desired_start
    if start < end:
        newer = client.funding(coin, start, end)
        if newer:
            total += upsert_funding(con, newer)
    return total


@dataclass(frozen=True)
class SeriesGapReport:
    coin: str
    interval: str
    count: int
    first_t: int | None
    last_t: int | None
    gaps: tuple[tuple[int, int, int], ...]  # (last_present_t, next_present_t, missing_bars)


def check_gaps(con: sqlite3.Connection, coin: str, interval: str) -> SeriesGapReport:
    if interval not in INTERVAL_MS:
        raise ValueError(f"unknown interval: {interval}")
    step = INTERVAL_MS[interval]
    candles = load_candles(con, coin, interval)
    if not candles:
        return SeriesGapReport(coin, interval, 0, None, None, ())
    times = [c.t for c in candles]
    raw_gaps = find_gaps(times, step)
    detailed = tuple((a, b, (b - a) // step - 1) for a, b in raw_gaps)
    return SeriesGapReport(coin, interval, len(candles), times[0], times[-1], detailed)


class Collector:
    """Coordinates rate-limited collection across multiple coins and intervals."""

    def __init__(
        self,
        con: sqlite3.Connection,
        client: InfoClient,
        limiter: RateLimiter | None = None,
        now_fn: Callable[[], int] = _now_ms,
    ) -> None:
        self.con = con
        self.client = client
        self.limiter = limiter
        self._now = now_fn

    def collect_all(
        self,
        coins: tuple[str, ...],
        intervals: tuple[str, ...],
        funding_days: int = DEFAULT_FUNDING_DAYS,
        backfill_earlier_funding: bool = False,
    ) -> dict[str, object]:
        now = self._now()
        candle_written: dict[str, int] = {}
        funding_written: dict[str, int] = {}
        for coin in coins:
            for iv in intervals:
                n = update(self.con, self.client, coin, iv, now_ms=now)
                candle_written[f"{coin}:{iv}"] = n
            if funding_days > 0:
                nf = backfill_funding(
                    self.con,
                    self.client,
                    coin,
                    now_ms=now,
                    default_days=funding_days,
                    backfill_earlier=backfill_earlier_funding,
                )
                funding_written[coin] = nf
        return {
            "candles_written": candle_written,
            "funding_written": funding_written,
            "weight_used": self.limiter.total_acquired if self.limiter else 0.0,
        }
