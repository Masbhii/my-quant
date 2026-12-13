"""Read-only Hyperliquid /info client with strict parsing, rate limiting and safe pagination.

Transport is injectable so every code path is testable offline. The default transport uses
urllib from the standard library. Response shapes below were taken from the official SDK's
recorded cassettes; the agent MUST still capture fresh fixtures from the live API.
"""

from __future__ import annotations

import json
import time
import urllib.request
from collections.abc import Callable
from typing import Any

from .types import AssetMeta, Candle, FundingPoint

MAINNET_URL = "https://api.hyperliquid.xyz"
TESTNET_URL = "https://api.hyperliquid-testnet.xyz"
HOUR_MS = 3_600_000
INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": HOUR_MS,
    "4h": 4 * HOUR_MS,
    "1d": 24 * HOUR_MS,
}
CANDLE_CAP = 5000  # candleSnapshot only serves the most recent 5000 candles per coin/interval

Transport = Callable[[dict[str, Any]], Any]


class ParseError(ValueError):
    pass


def parse_candle(raw: dict[str, Any], coin: str, interval: str) -> Candle:
    """Numerics arrive as strings except `n`. Reject anything malformed instead of guessing."""
    try:
        c = Candle(
            coin=coin,
            interval=interval,
            t=int(raw["t"]),
            close_t=int(raw["T"]),
            open=float(raw["o"]),
            high=float(raw["h"]),
            low=float(raw["l"]),
            close=float(raw["c"]),
            volume=float(raw["v"]),
            trades=int(raw["n"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ParseError(f"bad candle {raw!r}: {exc}") from exc
    if not (c.low <= min(c.open, c.close) and c.high >= max(c.open, c.close)):
        raise ParseError(f"inconsistent OHLC {raw!r}")
    if c.close_t < c.t:
        raise ParseError(f"close before open {raw!r}")
    return c


def parse_funding(raw: dict[str, Any]) -> FundingPoint:
    try:
        return FundingPoint(
            coin=str(raw["coin"]),
            time=int(raw["time"]),
            rate=float(raw["fundingRate"]),
            premium=float(raw["premium"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ParseError(f"bad funding row {raw!r}: {exc}") from exc


def parse_meta(raw: dict[str, Any]) -> dict[str, AssetMeta]:
    try:
        return {
            u["name"]: AssetMeta(
                name=u["name"],
                sz_decimals=int(u["szDecimals"]),
                max_leverage=int(u["maxLeverage"]),
                only_isolated=bool(u.get("onlyIsolated", False)),
            )
            for u in raw["universe"]
            if not u.get("isDelisted", False)
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise ParseError(f"bad meta: {exc}") from exc


class RateLimiter:
    """Token bucket measured in request weight per minute. Clock and sleep are injectable."""

    def __init__(
        self,
        weight_per_min: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if weight_per_min <= 0:
            raise ValueError("weight_per_min must be positive")
        self.capacity = float(weight_per_min)
        self.rate = weight_per_min / 60.0
        self.tokens = float(weight_per_min)
        self._clock = clock
        self._sleep = sleep
        self._last = clock()

    def acquire(self, weight: float = 1.0) -> float:
        """Block until `weight` is available. Returns the seconds waited."""
        if weight > self.capacity:
            raise ValueError("weight exceeds bucket capacity")
        waited = 0.0
        while True:
            now = self._clock()
            self.tokens = min(self.capacity, self.tokens + (now - self._last) * self.rate)
            self._last = now
            if self.tokens >= weight:
                self.tokens -= weight
                return waited
            need = (weight - self.tokens) / self.rate
            self._sleep(need)
            waited += need


def urllib_transport(base_url: str = MAINNET_URL, timeout: float = 15.0) -> Transport:
    def post(payload: dict[str, Any]) -> Any:
        req = urllib.request.Request(
            base_url + "/info",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return json.loads(resp.read())

    return post


class InfoClient:
    # Docs (fetched 2026-12-12): IP budget 1200 weight/min; candleSnapshot and fundingHistory
    # cost 20 plus 1 per 60 (candles) or per 20 (funding) rows returned. Re-verify before use.
    DEFAULT_WEIGHT = 20.0
    CANDLE_ROWS_PER_WEIGHT = 60
    FUNDING_ROWS_PER_WEIGHT = 20

    def __init__(
        self,
        transport: Transport,
        limiter: RateLimiter | None = None,
        weight: float = DEFAULT_WEIGHT,
        retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._transport = transport
        self._limiter = limiter
        self._weight = weight
        self._retries = retries
        self._sleep = sleep

    def _call(self, payload: dict[str, Any]) -> Any:
        last: Exception | None = None
        for attempt in range(self._retries + 1):
            if self._limiter:
                self._limiter.acquire(self._weight)
            try:
                return self._transport(payload)
            except Exception as exc:  # network and HTTP errors: back off and retry
                last = exc
                self._sleep(min(2**attempt, 30))
        raise RuntimeError(f"info request failed after retries: {payload.get('type')}") from last

    def _charge_rows(self, rows: int, per_weight: int) -> None:
        if self._limiter and rows:
            self._limiter.acquire(float(-(-rows // per_weight)))

    def meta(self) -> dict[str, AssetMeta]:
        return parse_meta(self._call({"type": "meta"}))

    def candles(self, coin: str, interval: str, start_ms: int, end_ms: int) -> list[Candle]:
        """One request. The server returns at most the 5000 newest candles of the range."""
        raw = self._call(
            {
                "type": "candleSnapshot",
                "req": {
                    "coin": coin,
                    "interval": interval,
                    "startTime": start_ms,
                    "endTime": end_ms,
                },
            }
        )
        self._charge_rows(len(raw), self.CANDLE_ROWS_PER_WEIGHT)
        out = [parse_candle(r, coin, interval) for r in raw]
        out.sort(key=lambda c: c.t)
        return out

    def funding(self, coin: str, start_ms: int, end_ms: int | None = None) -> list[FundingPoint]:
        """Fetch ALL funding rows in [start, end], paging until the server stops advancing.

        The docs state no row cap, so never assume one: keep asking from the last time + 1
        until a page is empty or does not move forward.
        """
        rows: list[FundingPoint] = []
        cursor = start_ms
        while True:
            payload: dict[str, Any] = {"type": "fundingHistory", "coin": coin, "startTime": cursor}
            if end_ms is not None:
                payload["endTime"] = end_ms
            raw = self._call(payload)
            self._charge_rows(len(raw), self.FUNDING_ROWS_PER_WEIGHT)
            page = [parse_funding(r) for r in raw]
            page = [p for p in page if p.time >= cursor]
            if not page:
                break
            page.sort(key=lambda p: p.time)
            rows.extend(page)
            nxt = page[-1].time + 1
            if nxt <= cursor:
                break
            cursor = nxt
            if end_ms is not None and cursor > end_ms:
                break
        seen: dict[int, FundingPoint] = {p.time: p for p in rows}
        return [seen[k] for k in sorted(seen)]
