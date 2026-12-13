"""Read-only Hyperliquid /info client with strict parsing, rate limiting and safe pagination.

Transport is injectable so every code path is testable offline. The default transport uses
urllib from the standard library. Response shapes below were taken from the official SDK's
recorded cassettes; the agent MUST still capture fresh fixtures from the live API.
"""

from __future__ import annotations

import json
import math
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


def _strict_int(val: Any, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ParseError(f"{name} must be int, got {val!r}")
    return val


def _strict_bool(val: Any, name: str) -> bool:
    if not isinstance(val, bool):
        raise ParseError(f"{name} must be bool, got {val!r}")
    return val


def _strict_str(val: Any, name: str) -> str:
    if not isinstance(val, str):
        raise ParseError(f"{name} must be str, got {val!r}")
    return val


def _strict_str_float(val: Any, name: str) -> float:
    if not isinstance(val, str) or val != val.strip() or not val:
        raise ParseError(f"{name} must be a numeric string, got {val!r}")
    try:
        out = float(val)
    except ValueError as exc:
        raise ParseError(f"{name} is not a float: {val!r}") from exc
    if not math.isfinite(out):
        raise ParseError(f"{name} must be finite, got {val!r}")
    return out


def parse_candle(raw: dict[str, Any], coin: str, interval: str) -> Candle:
    """Numerics arrive as strings except `n`, `t`, `T`. Reject anything malformed."""
    if not isinstance(raw, dict):
        raise ParseError(f"candle must be dict, got {type(raw).__name__}")
    try:
        raw_coin = _strict_str(raw["s"], "s")
        raw_interval = _strict_str(raw["i"], "i")
        if raw_coin != coin or raw_interval != interval:
            raise ParseError(
                f"candle coin/interval mismatch: expected ({coin}, {interval}), "
                f"got ({raw_coin}, {raw_interval})"
            )
        c = Candle(
            coin=coin,
            interval=interval,
            t=_strict_int(raw["t"], "t"),
            close_t=_strict_int(raw["T"], "T"),
            open=_strict_str_float(raw["o"], "o"),
            high=_strict_str_float(raw["h"], "h"),
            low=_strict_str_float(raw["l"], "l"),
            close=_strict_str_float(raw["c"], "c"),
            volume=_strict_str_float(raw["v"], "v"),
            trades=_strict_int(raw["n"], "n"),
        )
    except KeyError as exc:
        raise ParseError(f"missing candle key {exc} in {raw!r}") from exc
    if c.volume < 0 or c.trades < 0:
        raise ParseError(f"negative volume or trades {raw!r}")
    if not (c.low <= min(c.open, c.close) and c.high >= max(c.open, c.close)):
        raise ParseError(f"inconsistent OHLC {raw!r}")
    if c.close_t < c.t:
        raise ParseError(f"close before open {raw!r}")
    return c


def parse_funding(raw: dict[str, Any]) -> FundingPoint:
    if not isinstance(raw, dict):
        raise ParseError(f"funding row must be dict, got {type(raw).__name__}")
    try:
        return FundingPoint(
            coin=_strict_str(raw["coin"], "coin"),
            time=_strict_int(raw["time"], "time"),
            rate=_strict_str_float(raw["fundingRate"], "fundingRate"),
            premium=_strict_str_float(raw["premium"], "premium"),
        )
    except KeyError as exc:
        raise ParseError(f"missing funding key {exc} in {raw!r}") from exc


def parse_meta(raw: dict[str, Any]) -> dict[str, AssetMeta]:
    if not isinstance(raw, dict) or not isinstance(raw.get("universe"), list):
        raise ParseError("bad meta: expected dict with universe list")
    out: dict[str, AssetMeta] = {}
    for u in raw["universe"]:
        if not isinstance(u, dict):
            raise ParseError(f"bad meta universe entry: {u!r}")
        if "isDelisted" in u and _strict_bool(u["isDelisted"], "isDelisted"):
            continue
        try:
            name = _strict_str(u["name"], "name")
            sz_decimals = _strict_int(u["szDecimals"], "szDecimals")
            max_leverage = _strict_int(u["maxLeverage"], "maxLeverage")
        except KeyError as exc:
            raise ParseError(f"bad meta entry missing {exc}") from exc
        only_isolated = (
            _strict_bool(u["onlyIsolated"], "onlyIsolated") if "onlyIsolated" in u else False
        )
        margin_table_id = (
            _strict_int(u["marginTableId"], "marginTableId") if "marginTableId" in u else 0
        )
        out[name] = AssetMeta(
            name=name,
            sz_decimals=sz_decimals,
            max_leverage=max_leverage,
            only_isolated=only_isolated,
            margin_table_id=margin_table_id,
        )
    return out


def parse_margin_tables(raw: dict[str, Any]) -> dict[int, list[tuple[float, int]]]:
    """Parse marginTables from `meta` into {table_id: [(lower_bound_usd, max_leverage), ...]}.

    Per Hyperliquid docs, marginTableId < 50 means a single tier with maxLeverage == table_id.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("marginTables"), list):
        raise ParseError("bad meta: expected marginTables list")
    tables: dict[int, list[tuple[float, int]]] = {}
    for entry in raw["marginTables"]:
        if not isinstance(entry, list) or len(entry) != 2 or not isinstance(entry[1], dict):
            raise ParseError(f"bad marginTables entry: {entry!r}")
        tid = _strict_int(entry[0], "marginTableId")
        tiers_raw = entry[1].get("marginTiers")
        if not isinstance(tiers_raw, list) or not tiers_raw:
            raise ParseError(f"bad marginTiers for table {tid}")
        tiers: list[tuple[float, int]] = []
        for t in tiers_raw:
            if not isinstance(t, dict):
                raise ParseError(f"bad marginTier {t!r}")
            try:
                lb = _strict_str_float(t["lowerBound"], "lowerBound")
                ml = _strict_int(t["maxLeverage"], "maxLeverage")
            except KeyError as exc:
                raise ParseError(f"missing marginTier key {exc}") from exc
            tiers.append((lb, ml))
        tables[tid] = tiers
    if isinstance(raw.get("universe"), list):
        for u in raw["universe"]:
            if isinstance(u, dict) and "marginTableId" in u:
                tid = _strict_int(u["marginTableId"], "marginTableId")
                if tid < 50 and tid not in tables:
                    tables[tid] = [(0.0, tid)]
    return tables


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
        self.total_acquired = 0.0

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
                self.total_acquired += weight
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
        if not isinstance(raw, list):
            raise ParseError(f"candleSnapshot expected list, got {type(raw).__name__}")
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
            if not isinstance(raw, list):
                raise ParseError(f"fundingHistory expected list, got {type(raw).__name__}")
            self._charge_rows(len(raw), self.FUNDING_ROWS_PER_WEIGHT)
            page = [parse_funding(r) for r in raw]
            for p in page:
                if p.coin != coin:
                    raise ParseError(f"fundingHistory coin mismatch: expected {coin}, got {p.coin}")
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
