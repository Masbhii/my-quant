"""SQLite store for candles and funding. Idempotent upserts, gap detection, no server needed."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from .types import Candle, FundingPoint

SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
    coin TEXT NOT NULL, interval TEXT NOT NULL, t INTEGER NOT NULL, close_t INTEGER NOT NULL,
    o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL,
    v REAL NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (coin, interval, t)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS funding (
    coin TEXT NOT NULL, time INTEGER NOT NULL, rate REAL NOT NULL, premium REAL NOT NULL,
    PRIMARY KEY (coin, time)
) WITHOUT ROWID;
"""


def connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con


def upsert_candles(con: sqlite3.Connection, candles: Iterable[Candle]) -> int:
    """Insert or replace: a still-forming candle is overwritten by its final form."""
    rows = [
        (c.coin, c.interval, c.t, c.close_t, c.open, c.high, c.low, c.close, c.volume, c.trades)
        for c in candles
    ]
    with con:
        con.executemany(
            "INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(coin, interval, t) DO UPDATE SET close_t=excluded.close_t, o=excluded.o, "
            "h=excluded.h, l=excluded.l, c=excluded.c, v=excluded.v, n=excluded.n",
            rows,
        )
    return len(rows)


def upsert_funding(con: sqlite3.Connection, points: Iterable[FundingPoint]) -> int:
    rows = [(p.coin, p.time, p.rate, p.premium) for p in points]
    with con:
        con.executemany(
            "INSERT INTO funding VALUES (?,?,?,?) "
            "ON CONFLICT(coin, time) DO UPDATE SET rate=excluded.rate, premium=excluded.premium",
            rows,
        )
    return len(rows)


def load_candles(
    con: sqlite3.Connection,
    coin: str,
    interval: str,
    start: int | None = None,
    end: int | None = None,
) -> list[Candle]:
    q = "SELECT t, close_t, o, h, l, c, v, n FROM candles WHERE coin=? AND interval=?"
    args: list[object] = [coin, interval]
    if start is not None:
        q += " AND t>=?"
        args.append(start)
    if end is not None:
        q += " AND t<=?"
        args.append(end)
    q += " ORDER BY t"
    return [Candle(coin, interval, *r) for r in con.execute(q, args)]


def load_funding(con: sqlite3.Connection, coin: str) -> list[FundingPoint]:
    cur = con.execute("SELECT time, rate, premium FROM funding WHERE coin=? ORDER BY time", (coin,))
    return [FundingPoint(coin, *r) for r in cur]


def find_gaps(times: list[int], step_ms: int) -> list[tuple[int, int]]:
    """Return (last_present, next_present) for each place where bars are missing."""
    gaps = []
    for a, b in zip(times, times[1:], strict=False):
        if b - a > step_ms:
            gaps.append((a, b))
    return gaps


def latest_time(con: sqlite3.Connection, coin: str, interval: str) -> int | None:
    row = con.execute(
        "SELECT MAX(t) FROM candles WHERE coin=? AND interval=?", (coin, interval)
    ).fetchone()
    return row[0]


def latest_funding_time(con: sqlite3.Connection, coin: str) -> int | None:
    row = con.execute("SELECT MAX(time) FROM funding WHERE coin=?", (coin,)).fetchone()
    return row[0]


def earliest_funding_time(con: sqlite3.Connection, coin: str) -> int | None:
    row = con.execute("SELECT MIN(time) FROM funding WHERE coin=?", (coin,)).fetchone()
    return row[0]


def list_series(con: sqlite3.Connection) -> list[tuple[str, str]]:
    cur = con.execute("SELECT DISTINCT coin, interval FROM candles ORDER BY coin, interval")
    return [(r[0], r[1]) for r in cur]
