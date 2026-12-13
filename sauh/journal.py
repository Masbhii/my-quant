"""Append-only SQLite journal for orders, fills, positions, equity snapshots and events.

Every table is append-only so the full audit trail survives crashes and restarts. Open positions,
bar-processed markers, and the sticky kill switch are reconstructed directly from the journal.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from .backtest import BtConfig, BtResult, Trade
from .metrics import Summary, wilson_interval
from .sizing import DAY_MS
from .strategies import Bars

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

CREATE TABLE IF NOT EXISTS backtest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at_ms INTEGER NOT NULL,
    strategy TEXT NOT NULL,
    coin TEXT NOT NULL,
    interval TEXT NOT NULL,
    params_json TEXT NOT NULL,
    git_commit TEXT NOT NULL,
    data_start_t INTEGER,
    data_end_t INTEGER,
    bars_count INTEGER NOT NULL,
    cost_config_json TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    data_fingerprint TEXT NOT NULL,
    run_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS backtest_trades (
    run_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    side INTEGER NOT NULL,
    entry_i INTEGER NOT NULL,
    exit_i INTEGER NOT NULL,
    entry_px REAL NOT NULL,
    exit_px REAL NOT NULL,
    size REAL NOT NULL,
    risk_usd REAL NOT NULL,
    fees REAL NOT NULL,
    funding REAL NOT NULL,
    pnl REAL NOT NULL,
    r REAL NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (run_id, seq),
    FOREIGN KEY (run_id) REFERENCES backtest_runs(id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS backtest_equity (
    run_id INTEGER NOT NULL,
    bar_i INTEGER NOT NULL,
    bar_t INTEGER NOT NULL,
    equity REAL NOT NULL,
    PRIMARY KEY (run_id, bar_i),
    FOREIGN KEY (run_id) REFERENCES backtest_runs(id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tested_combinations (
    coin TEXT NOT NULL,
    strategy TEXT NOT NULL,
    interval TEXT NOT NULL,
    params_json TEXT NOT NULL,
    first_ts_ms INTEGER NOT NULL,
    PRIMARY KEY (coin, strategy, interval, params_json)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS trg_backtest_runs_no_update
BEFORE UPDATE ON backtest_runs
BEGIN
    SELECT RAISE(ABORT, 'backtest_runs is immutable');
END;
CREATE TRIGGER IF NOT EXISTS trg_backtest_runs_no_delete
BEFORE DELETE ON backtest_runs
BEGIN
    SELECT RAISE(ABORT, 'backtest_runs is immutable');
END;
CREATE TRIGGER IF NOT EXISTS trg_backtest_trades_no_update
BEFORE UPDATE ON backtest_trades
BEGIN
    SELECT RAISE(ABORT, 'backtest_trades is immutable');
END;
CREATE TRIGGER IF NOT EXISTS trg_backtest_trades_no_delete
BEFORE DELETE ON backtest_trades
BEGIN
    SELECT RAISE(ABORT, 'backtest_trades is immutable');
END;
CREATE TRIGGER IF NOT EXISTS trg_backtest_equity_no_update
BEFORE UPDATE ON backtest_equity
BEGIN
    SELECT RAISE(ABORT, 'backtest_equity is immutable');
END;
CREATE TRIGGER IF NOT EXISTS trg_backtest_equity_no_delete
BEFORE DELETE ON backtest_equity
BEGIN
    SELECT RAISE(ABORT, 'backtest_equity is immutable');
END;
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


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sanitize_summary(summary: Summary) -> dict[str, Any]:
    raw = summary.as_dict()

    def _clean(v: Any) -> Any:
        if isinstance(v, float):
            if math.isnan(v):
                return None
            if math.isinf(v):
                return "inf" if v > 0 else "-inf"
            return v
        if isinstance(v, list | tuple):
            return [_clean(x) for x in v]
        return v

    return {k: _clean(v) for k, v in raw.items()}


def data_fingerprint(bars: Bars) -> str:
    """Deterministic SHA256 fingerprint over all OHLC + timestamp + funding arrays."""
    h = hashlib.sha256()
    for arr in (bars.t, bars.o, bars.h, bars.l, bars.c, bars.funding):
        h.update(np.ascontiguousarray(arr).tobytes())
    return h.hexdigest()


def cost_config_dict(cfg: BtConfig) -> dict[str, Any]:
    return {
        "equity0": cfg.equity0,
        "risk_pct": cfg.risk_pct,
        "taker_fee": cfg.taker_fee,
        "maker_fee": cfg.maker_fee,
        "slippage_bps": cfg.slippage_bps,
        "max_leverage": cfg.max_leverage,
        "exchange_max_leverage": cfg.exchange_max_leverage,
        "sz_decimals": cfg.sz_decimals,
        "min_notional": cfg.min_notional,
    }


def compute_run_hash(
    *,
    strategy: str,
    coin: str,
    interval: str,
    params: dict[str, Any],
    cfg: BtConfig,
    fingerprint: str,
) -> str:
    """Deterministic SHA256 identifying the exact backtest inputs (excluding wall-clock time)."""
    payload = _canonical_json(
        {
            "strategy": strategy,
            "coin": coin,
            "interval": interval,
            "params": params,
            "cost_config": cost_config_dict(cfg),
            "data_fingerprint": fingerprint,
        }
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def current_git_commit() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], stderr=subprocess.DEVNULL, text=True
        ).strip()
        return out or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def record_tested_combination(
    con: sqlite3.Connection,
    *,
    coin: str,
    strategy: str,
    interval: str,
    params: dict[str, Any],
    ts_ms: int,
) -> None:
    """Idempotently record a tested parameter combination for multiple-testing correction (D32)."""
    with con:
        con.execute(
            "INSERT OR IGNORE INTO tested_combinations "
            "(coin, strategy, interval, params_json, first_ts_ms) VALUES (?,?,?,?,?)",
            (coin, strategy, interval, _canonical_json(params), ts_ms),
        )


def count_tested_combinations(con: sqlite3.Connection, coin: str) -> int:
    row = con.execute("SELECT COUNT(*) FROM tested_combinations WHERE coin=?", (coin,)).fetchone()
    return int(row[0]) if row else 0


@dataclass(frozen=True)
class StoredRun:
    id: int
    created_at_ms: int
    strategy: str
    coin: str
    interval: str
    params: dict[str, Any]
    git_commit: str
    data_start_t: int | None
    data_end_t: int | None
    bars_count: int
    cost_config: dict[str, Any]
    summary: dict[str, Any]
    data_fingerprint: str
    run_hash: str


@dataclass(frozen=True)
class LoadedRun:
    meta: StoredRun
    trades: list[Trade]
    bar_times: np.ndarray
    equity: np.ndarray


def save_backtest_run(
    con: sqlite3.Connection,
    *,
    strategy: str,
    coin: str,
    interval: str,
    params: dict[str, Any],
    cfg: BtConfig,
    bars: Bars,
    res: BtResult,
    summary: Summary,
    ts_ms: int,
    git_commit: str | None = None,
) -> StoredRun:
    """Persist an immutable backtest run, its trades, its equity curve, and tested combo count."""
    init_journal(con)
    fp = data_fingerprint(bars)
    rhash = compute_run_hash(
        strategy=strategy, coin=coin, interval=interval, params=params, cfg=cfg, fingerprint=fp
    )
    commit = current_git_commit() if git_commit is None else git_commit
    params_json = _canonical_json(params)
    cost_json = _canonical_json(cost_config_dict(cfg))
    summary_dict = _sanitize_summary(summary)
    summary_json = _canonical_json(summary_dict)
    start_t = int(bars.t[0]) if len(bars) > 0 else None
    end_t = int(bars.t[-1]) if len(bars) > 0 else None

    with con:
        cur = con.execute(
            "INSERT INTO backtest_runs "
            "(created_at_ms, strategy, coin, interval, params_json, git_commit, "
            "data_start_t, data_end_t, bars_count, cost_config_json, summary_json, "
            "data_fingerprint, run_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ts_ms,
                strategy,
                coin,
                interval,
                params_json,
                commit,
                start_t,
                end_t,
                len(bars),
                cost_json,
                summary_json,
                fp,
                rhash,
            ),
        )
        run_id = int(cur.lastrowid or 0)
        if res.trades:
            con.executemany(
                "INSERT INTO backtest_trades VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        run_id,
                        seq,
                        t.side,
                        t.entry_i,
                        t.exit_i,
                        t.entry_px,
                        t.exit_px,
                        t.size,
                        t.risk_usd,
                        t.fees,
                        t.funding,
                        t.pnl,
                        t.r,
                        t.reason,
                    )
                    for seq, t in enumerate(res.trades)
                ],
            )
        if len(res.equity) > 0:
            con.executemany(
                "INSERT INTO backtest_equity VALUES (?,?,?,?)",
                [(run_id, i, int(bars.t[i]), float(res.equity[i])) for i in range(len(res.equity))],
            )
        con.execute(
            "INSERT OR IGNORE INTO tested_combinations "
            "(coin, strategy, interval, params_json, first_ts_ms) VALUES (?,?,?,?,?)",
            (coin, strategy, interval, params_json, ts_ms),
        )

    return StoredRun(
        id=run_id,
        created_at_ms=ts_ms,
        strategy=strategy,
        coin=coin,
        interval=interval,
        params=dict(params),
        git_commit=commit,
        data_start_t=start_t,
        data_end_t=end_t,
        bars_count=len(bars),
        cost_config=cost_config_dict(cfg),
        summary=summary_dict,
        data_fingerprint=fp,
        run_hash=rhash,
    )


def _row_to_stored_run(row: tuple[Any, ...]) -> StoredRun:
    return StoredRun(
        id=int(row[0]),
        created_at_ms=int(row[1]),
        strategy=str(row[2]),
        coin=str(row[3]),
        interval=str(row[4]),
        params=json.loads(row[5]),
        git_commit=str(row[6]),
        data_start_t=int(row[7]) if row[7] is not None else None,
        data_end_t=int(row[8]) if row[8] is not None else None,
        bars_count=int(row[9]),
        cost_config=json.loads(row[10]),
        summary=json.loads(row[11]),
        data_fingerprint=str(row[12]),
        run_hash=str(row[13]),
    )


def list_backtest_runs(
    con: sqlite3.Connection,
    *,
    coin: str | None = None,
    strategy: str | None = None,
    limit: int = 20,
) -> list[StoredRun]:
    init_journal(con)
    q = (
        "SELECT id, created_at_ms, strategy, coin, interval, params_json, git_commit, "
        "data_start_t, data_end_t, bars_count, cost_config_json, summary_json, "
        "data_fingerprint, run_hash FROM backtest_runs WHERE 1=1"
    )
    args: list[object] = []
    if coin is not None:
        q += " AND coin=?"
        args.append(coin)
    if strategy is not None:
        q += " AND strategy=?"
        args.append(strategy)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return [_row_to_stored_run(r) for r in con.execute(q, args)]


def load_backtest_run(con: sqlite3.Connection, run_id: int) -> LoadedRun | None:
    """Reopen a saved backtest run (meta, trades, equity) from SQLite without re-running."""
    init_journal(con)
    row = con.execute(
        "SELECT id, created_at_ms, strategy, coin, interval, params_json, git_commit, "
        "data_start_t, data_end_t, bars_count, cost_config_json, summary_json, "
        "data_fingerprint, run_hash FROM backtest_runs WHERE id=?",
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    meta = _row_to_stored_run(row)
    trade_rows = con.execute(
        "SELECT side, entry_i, exit_i, entry_px, exit_px, size, risk_usd, fees, funding, "
        "pnl, r, reason FROM backtest_trades WHERE run_id=? ORDER BY seq",
        (run_id,),
    ).fetchall()
    trades = [
        Trade(
            side=int(r[0]),
            entry_i=int(r[1]),
            exit_i=int(r[2]),
            entry_px=float(r[3]),
            exit_px=float(r[4]),
            size=float(r[5]),
            risk_usd=float(r[6]),
            fees=float(r[7]),
            funding=float(r[8]),
            pnl=float(r[9]),
            r=float(r[10]),
            reason=str(r[11]),
        )
        for r in trade_rows
    ]
    eq_rows = con.execute(
        "SELECT bar_t, equity FROM backtest_equity WHERE run_id=? ORDER BY bar_i",
        (run_id,),
    ).fetchall()
    bar_times = np.array([int(r[0]) for r in eq_rows], dtype=np.int64)
    equity = np.array([float(r[1]) for r in eq_rows], dtype=np.float64)
    return LoadedRun(meta=meta, trades=trades, bar_times=bar_times, equity=equity)
