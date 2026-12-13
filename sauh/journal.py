"""Append-only SQLite journal for orders, fills, positions, equity snapshots and events.

Every table is append-only so the full audit trail survives crashes and restarts. Open positions,
bar-processed markers, and the sticky kill switch are reconstructed directly from the journal.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .metrics import Summary, wilson_interval
from .sizing import DAY_MS

JOURNAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    mode TEXT NOT NULL,
    coin TEXT NOT NULL,
    side INTEGER NOT NULL,
    size REAL NOT NULL,
    limit_px REAL NOT NULL,
    order_type TEXT NOT NULL,
    reduce_only INTEGER NOT NULL,
    cloid TEXT,
    status TEXT NOT NULL,
    bar_t INTEGER
);
CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    mode TEXT NOT NULL,
    coin TEXT NOT NULL,
    side INTEGER NOT NULL,
    size REAL NOT NULL,
    fill_px REAL NOT NULL,
    fee_usd REAL NOT NULL,
    funding_usd REAL NOT NULL,
    pnl_usd REAL,
    r_mult REAL,
    reason TEXT NOT NULL,
    cloid TEXT,
    bar_t INTEGER
);
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    mode TEXT NOT NULL,
    coin TEXT NOT NULL,
    side INTEGER NOT NULL,
    size REAL NOT NULL,
    entry_px REAL NOT NULL,
    stop_px REAL NOT NULL,
    risk_usd REAL NOT NULL,
    entry_bar_t INTEGER NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS equity_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    mode TEXT NOT NULL,
    cash REAL NOT NULL,
    unrealized REAL NOT NULL,
    equity REAL NOT NULL,
    peak REAL NOT NULL,
    day_start_equity REAL NOT NULL,
    killed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    mode TEXT NOT NULL,
    kind TEXT NOT NULL,
    coin TEXT,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_mode_kind ON events (mode, kind, ts_ms);
CREATE INDEX IF NOT EXISTS idx_fills_mode_ts ON fills (mode, ts_ms);
CREATE INDEX IF NOT EXISTS idx_positions_mode_coin ON positions (mode, coin, id);
"""


def init_journal(con: sqlite3.Connection) -> None:
    con.executescript(JOURNAL_SCHEMA)


@dataclass(frozen=True, slots=True)
class OpenPosition:
    coin: str
    side: int
    size: float
    entry_px: float
    stop_px: float
    risk_usd: float
    entry_bar_t: int
    entry_fee: float = 0.0
    funding_paid: float = 0.0


@dataclass(frozen=True, slots=True)
class EquityState:
    ts_ms: int
    cash: float
    unrealized: float
    equity: float
    peak: float
    day_start_equity: float
    killed: bool


def record_order(
    con: sqlite3.Connection,
    *,
    ts_ms: int,
    mode: str,
    coin: str,
    side: int,
    size: float,
    limit_px: float,
    order_type: str,
    reduce_only: bool,
    status: str,
    cloid: str | None = None,
    bar_t: int | None = None,
) -> None:
    with con:
        con.execute(
            "INSERT INTO orders "
            "(ts_ms, mode, coin, side, size, limit_px, order_type, "
            "reduce_only, cloid, status, bar_t) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                ts_ms,
                mode,
                coin,
                side,
                size,
                limit_px,
                order_type,
                int(reduce_only),
                cloid,
                status,
                bar_t,
            ),
        )


def record_fill(
    con: sqlite3.Connection,
    *,
    ts_ms: int,
    mode: str,
    coin: str,
    side: int,
    size: float,
    fill_px: float,
    fee_usd: float,
    funding_usd: float = 0.0,
    pnl_usd: float | None = None,
    r_mult: float | None = None,
    reason: str = "entry",
    cloid: str | None = None,
    bar_t: int | None = None,
) -> None:
    with con:
        con.execute(
            "INSERT INTO fills "
            "(ts_ms, mode, coin, side, size, fill_px, fee_usd, funding_usd, "
            "pnl_usd, r_mult, reason, cloid, bar_t) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ts_ms,
                mode,
                coin,
                side,
                size,
                fill_px,
                fee_usd,
                funding_usd,
                pnl_usd,
                r_mult,
                reason,
                cloid,
                bar_t,
            ),
        )


def record_position(
    con: sqlite3.Connection,
    *,
    ts_ms: int,
    mode: str,
    coin: str,
    side: int,
    size: float,
    entry_px: float,
    stop_px: float,
    risk_usd: float,
    entry_bar_t: int,
    status: str,
) -> None:
    with con:
        con.execute(
            "INSERT INTO positions "
            "(ts_ms, mode, coin, side, size, entry_px, stop_px, risk_usd, entry_bar_t, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (ts_ms, mode, coin, side, size, entry_px, stop_px, risk_usd, entry_bar_t, status),
        )


def record_equity(
    con: sqlite3.Connection,
    *,
    ts_ms: int,
    mode: str,
    cash: float,
    unrealized: float,
    equity: float,
    peak: float,
    day_start_equity: float,
    killed: bool,
) -> None:
    with con:
        con.execute(
            "INSERT INTO equity_snapshots "
            "(ts_ms, mode, cash, unrealized, equity, peak, day_start_equity, killed) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (ts_ms, mode, cash, unrealized, equity, peak, day_start_equity, int(killed)),
        )


def record_event(
    con: sqlite3.Connection,
    *,
    ts_ms: int,
    mode: str,
    kind: str,
    detail: str,
    coin: str | None = None,
) -> None:
    with con:
        con.execute(
            "INSERT INTO events (ts_ms, mode, kind, coin, detail) VALUES (?,?,?,?,?)",
            (ts_ms, mode, kind, coin, detail),
        )


def load_open_positions(con: sqlite3.Connection, mode: str) -> dict[str, OpenPosition]:
    """Reconstruct open positions from the latest append-only row per coin."""
    cur = con.execute(
        """
        SELECT p.coin, p.side, p.size, p.entry_px, p.stop_px, p.risk_usd, p.entry_bar_t, p.status
        FROM positions p
        INNER JOIN (
            SELECT coin, MAX(id) AS max_id FROM positions WHERE mode=? GROUP BY coin
        ) latest ON p.id = latest.max_id
        WHERE p.status = 'OPEN'
        """,
        (mode,),
    )
    out: dict[str, OpenPosition] = {}
    for coin, side, size, entry_px, stop_px, risk_usd, entry_bar_t, _ in cur:
        # Recover entry fee from the matching entry fill if recorded.
        row = con.execute(
            "SELECT fee_usd FROM fills WHERE mode=? AND coin=? AND bar_t=? AND reason='entry' "
            "ORDER BY id DESC LIMIT 1",
            (mode, coin, entry_bar_t),
        ).fetchone()
        entry_fee = float(row[0]) if row else 0.0
        out[coin] = OpenPosition(
            coin=coin,
            side=int(side),
            size=float(size),
            entry_px=float(entry_px),
            stop_px=float(stop_px),
            risk_usd=float(risk_usd),
            entry_bar_t=int(entry_bar_t),
            entry_fee=entry_fee,
        )
    return out


def load_latest_equity(con: sqlite3.Connection, mode: str) -> EquityState | None:
    row = con.execute(
        "SELECT ts_ms, cash, unrealized, equity, peak, day_start_equity, killed "
        "FROM equity_snapshots WHERE mode=? ORDER BY id DESC LIMIT 1",
        (mode,),
    ).fetchone()
    if row is None:
        return None
    return EquityState(
        ts_ms=int(row[0]),
        cash=float(row[1]),
        unrealized=float(row[2]),
        equity=float(row[3]),
        peak=float(row[4]),
        day_start_equity=float(row[5]),
        killed=bool(row[6]),
    )


def bar_processed(con: sqlite3.Connection, mode: str, coin: str, bar_t: int) -> bool:
    row = con.execute(
        "SELECT 1 FROM events "
        "WHERE mode=? AND kind='BAR_PROCESSED' AND coin=? AND detail=? LIMIT 1",
        (mode, coin, str(bar_t)),
    ).fetchone()
    return row is not None


def mark_bar_processed(
    con: sqlite3.Connection, ts_ms: int, mode: str, coin: str, bar_t: int
) -> None:
    record_event(con, ts_ms=ts_ms, mode=mode, kind="BAR_PROCESSED", coin=coin, detail=str(bar_t))


def latest_heartbeat_ms(con: sqlite3.Connection, mode: str | None = None) -> int | None:
    if mode is None:
        row = con.execute("SELECT MAX(ts_ms) FROM events WHERE kind='HEARTBEAT'").fetchone()
    else:
        row = con.execute(
            "SELECT MAX(ts_ms) FROM events WHERE mode=? AND kind='HEARTBEAT'", (mode,)
        ).fetchone()
    return int(row[0]) if row and row[0] is not None else None


@dataclass(frozen=True)
class DailyReport:
    day: str
    mode: str
    closed_trades: int
    wins: int
    win_rate: float
    win_rate_ci: tuple[float, float]
    mean_r: float
    pnl_usd: float
    fees_usd: float
    funding_usd: float
    start_equity: float | None
    end_equity: float | None
    killed: bool
    events: dict[str, int]


def build_daily_report(con: sqlite3.Connection, day: str, mode: str = "paper") -> DailyReport:
    """Compute a daily report for UTC `YYYY-MM-DD` with sample-size and Wilson CI discipline."""
    dt = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
    start_ms = int(dt.timestamp() * 1000)
    end_ms = start_ms + DAY_MS

    rows = con.execute(
        "SELECT pnl_usd, r_mult, fee_usd, funding_usd FROM fills "
        "WHERE mode=? AND ts_ms>=? AND ts_ms<? AND pnl_usd IS NOT NULL",
        (mode, start_ms, end_ms),
    ).fetchall()
    n = len(rows)
    wins = sum(1 for r in rows if float(r[0]) > 0)
    pnl_usd = sum(float(r[0]) for r in rows)
    mean_r = sum(float(r[1]) for r in rows) / n if n > 0 else 0.0
    fees_row = con.execute(
        "SELECT COALESCE(SUM(fee_usd), 0.0), COALESCE(SUM(funding_usd), 0.0) FROM fills "
        "WHERE mode=? AND ts_ms>=? AND ts_ms<?",
        (mode, start_ms, end_ms),
    ).fetchone()
    fees_usd = float(fees_row[0]) if fees_row else 0.0
    funding_usd = float(fees_row[1]) if fees_row else 0.0

    snaps = con.execute(
        "SELECT equity, killed FROM equity_snapshots "
        "WHERE mode=? AND ts_ms>=? AND ts_ms<? ORDER BY id",
        (mode, start_ms, end_ms),
    ).fetchall()
    start_eq = float(snaps[0][0]) if snaps else None
    end_eq = float(snaps[-1][0]) if snaps else None
    killed = any(bool(s[1]) for s in snaps)

    ev_rows = con.execute(
        "SELECT kind, COUNT(*) FROM events "
        "WHERE mode=? AND ts_ms>=? AND ts_ms<? AND kind != 'BAR_PROCESSED' GROUP BY kind",
        (mode, start_ms, end_ms),
    ).fetchall()
    events = {str(k): int(v) for k, v in ev_rows}

    return DailyReport(
        day=day,
        mode=mode,
        closed_trades=n,
        wins=wins,
        win_rate=wins / n if n > 0 else 0.0,
        win_rate_ci=wilson_interval(wins, n),
        mean_r=mean_r,
        pnl_usd=pnl_usd,
        fees_usd=fees_usd,
        funding_usd=funding_usd,
        start_equity=start_eq,
        end_equity=end_eq,
        killed=killed,
        events=events,
    )


def format_daily_report_id(rep: DailyReport) -> str:
    lines = [
        f"Laporan Harian Sauh ({rep.day} UTC, mode={rep.mode})",
        f"  Transaksi tutup (n) : {rep.closed_trades}",
    ]
    if rep.closed_trades > 0:
        lines.append(
            f"  Win rate            : {rep.win_rate * 100:.1f}% "
            f"(95% Wilson [{rep.win_rate_ci[0] * 100:.1f}%, {rep.win_rate_ci[1] * 100:.1f}%], "
            f"menang={rep.wins}/{rep.closed_trades})"
        )
        lines.append(f"  Rata-rata R         : {rep.mean_r:+.3f}R (n={rep.closed_trades})")
    else:
        lines.append("  Win rate            : n/a (n=0, tidak ada transaksi tutup)")
    lines.append(
        f"  PnL / Biaya / Fund  : ${rep.pnl_usd:+.2f} / fee ${rep.fees_usd:.2f} / "
        f"funding ${rep.funding_usd:+.2f}"
    )
    if rep.start_equity is not None and rep.end_equity is not None:
        lines.append(f"  Ekuitas (awal->akhir): ${rep.start_equity:.2f} -> ${rep.end_equity:.2f}")
    else:
        lines.append("  Ekuitas             : belum ada snapshot pada tanggal ini")
    lines.append(f"  Kill switch         : {'AKTIF (terkunci)' if rep.killed else 'tidak aktif'}")
    lines.append(f"  Kejadian            : {rep.events if rep.events else 'tidak ada'}")
    return "\n".join(lines)


def backup_db(src_path: str | Path, dest_path: str | Path) -> Path:
    """Online atomic SQLite backup using the stdlib `.backup()` API (safe under WAL mode)."""
    src = Path(src_path)
    dst = Path(dest_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_con = sqlite3.connect(str(src))
    dst_con = sqlite3.connect(str(dst))
    try:
        src_con.backup(dst_con)
    finally:
        dst_con.close()
        src_con.close()
    return dst


@dataclass(frozen=True)
class DriftReport:
    mode: str
    coin: str
    strategy: str
    live_n: int
    min_trades: int
    live_win_rate: float
    live_win_rate_ci: tuple[float, float]
    live_mean_r: float
    live_avg_fee_usd: float
    bt_n: int
    bt_win_rate_ci: tuple[float, float]
    bt_expectancy_r: float
    bt_expectancy_ci: tuple[float, float]
    status: str  # INSUFFICIENT_DATA | WITHIN_INTERVAL | DRIFT_DETECTED
    detail: str


def compute_drift(
    con: sqlite3.Connection,
    *,
    mode: str,
    coin: str,
    strategy: str,
    bt_summary: Summary,
    min_trades: int = 20,
) -> DriftReport:
    """Compare live/paper/testnet closed fills against backtest confidence intervals."""
    rows = con.execute(
        "SELECT pnl_usd, r_mult, fee_usd FROM fills "
        "WHERE mode=? AND coin=? AND pnl_usd IS NOT NULL ORDER BY id",
        (mode, coin),
    ).fetchall()
    n = len(rows)
    wins = sum(1 for r in rows if float(r[0]) > 0)
    mean_r = sum(float(r[1]) for r in rows) / n if n > 0 else 0.0
    avg_fee = sum(float(r[2]) for r in rows) / n if n > 0 else 0.0
    wr = wins / n if n > 0 else 0.0
    wr_ci = wilson_interval(wins, n)

    if n < min_trades:
        status = "INSUFFICIENT_DATA"
        detail = f"hanya {n} transaksi tutup (butuh minimal {min_trades} untuk uji drift)"
    else:
        reasons: list[str] = []
        if bt_summary.trades > 0 and mean_r < bt_summary.expectancy_ci[0]:
            reasons.append(
                f"rata-rata R ({mean_r:+.3f}) di bawah batas bawah CI backtest "
                f"({bt_summary.expectancy_ci[0]:+.3f})"
            )
        if bt_summary.trades > 0 and wr_ci[1] < bt_summary.win_rate_ci[0]:
            reasons.append(
                f"CI win rate atas ({wr_ci[1] * 100:.1f}%) di bawah CI bawah backtest "
                f"({bt_summary.win_rate_ci[0] * 100:.1f}%)"
            )
        if reasons:
            status = "DRIFT_DETECTED"
            detail = "; ".join(reasons)
        else:
            status = "WITHIN_INTERVAL"
            detail = "performa aktual berada dalam interval kepercayaan backtest"

    return DriftReport(
        mode=mode,
        coin=coin,
        strategy=strategy,
        live_n=n,
        min_trades=min_trades,
        live_win_rate=wr,
        live_win_rate_ci=wr_ci,
        live_mean_r=mean_r,
        live_avg_fee_usd=avg_fee,
        bt_n=bt_summary.trades,
        bt_win_rate_ci=bt_summary.win_rate_ci,
        bt_expectancy_r=bt_summary.expectancy_r,
        bt_expectancy_ci=bt_summary.expectancy_ci,
        status=status,
        detail=detail,
    )
