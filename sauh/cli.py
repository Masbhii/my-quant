"""Command-line entry point. Exit codes: 0 ok, 1 runtime failure, 2 usage or validation error.

Operator-facing text is Indonesian; machine output (``--json``) uses stable English error codes
(Appendix A). Secret values are never printed: findings report only file, line and variable name.
"""

from __future__ import annotations

import argparse
import inspect
import json
import math
import os
import platform
import re
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sauh.backtest import BtConfig, bars_from_db, run_backtest
from sauh.collector import (
    DEFAULT_FUNDING_DAYS,
    DEFAULT_WEIGHT_PER_MIN,
    IP_RATE_LIMIT_PER_MIN,
    Collector,
    check_gaps,
)
from sauh.config import ALLOWED_COINS, ConfigError, live_allowed, parse_config
from sauh.executor import Executor, HyperliquidSDKGateway, LiveGateError
from sauh.hl_info import (
    INTERVAL_MS,
    MAINNET_URL,
    TESTNET_URL,
    InfoClient,
    ParseError,
    RateLimiter,
    urllib_transport,
)
from sauh.journal import (
    backup_db,
    build_daily_report,
    compute_drift,
    count_tested_combinations,
    format_daily_report_id,
    init_journal,
    latest_heartbeat_ms,
    list_backtest_runs,
    load_backtest_run,
    record_tested_combination,
    save_backtest_run,
)
from sauh.metrics import summarize
from sauh.paper import PaperEngine
from sauh.store import connect, list_series
from sauh.strategies import STRATEGIES
from sauh.walkforward import (
    default_grid,
    evaluate_strategy,
    make_strategy_fn,
    render_results_markdown,
)

# Verified live mainnet meta (2026-12-13, F11): (sz_decimals, exchange_max_leverage).
COIN_META: dict[str, tuple[int, int]] = {
    "BTC": (5, 40),
    "ETH": (4, 25),
    "SOL": (2, 20),
    "HYPE": (2, 10),
}

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_USAGE = 2

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = REPO_ROOT / "data" / "sauh.db"
SKIP_DIRS = frozenset(
    {".git", ".venv", "venv", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"}
)
MAX_SCAN_BYTES = 2_000_000

# A variable whose NAME contains PRIVATE or SECRET, assigned a value that looks like a raw
# 32-byte key (64 hex chars, optional 0x). Covers KEY=..., KEY: ..., "KEY": "...", key = '...'.
_SECRET_ASSIGN = re.compile(
    r"""(?ix)
    (?P<name>[A-Z0-9_]*(?:PRIVATE|SECRET)[A-Z0-9_]*)
    ["']?\s*[:=]\s*["']?
    (?:0x)?(?P<value>[0-9a-f]{64})(?![0-9a-f])
    """
)


@dataclass(frozen=True)
class SecretFinding:
    path: str
    line: int
    name: str


def _iter_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            yield Path(dirpath) / fn


def scan_secrets(root: Path) -> list[SecretFinding]:
    """Return locations of PRIVATE/SECRET variables holding 64-hex values. Never the value."""
    findings: list[SecretFinding] = []
    for path in _iter_files(root):
        try:
            if path.stat().st_size > MAX_SCAN_BYTES:
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            for m in _SECRET_ASSIGN.finditer(line):
                rel = path.relative_to(root).as_posix()
                findings.append(SecretFinding(rel, lineno, m.group("name")))
    return findings


def _parse_csv(raw: str, allowed: Sequence[str], label: str) -> tuple[str, ...]:
    items = tuple(x.strip() for x in raw.split(",") if x.strip())
    bad = [x for x in items if x not in allowed]
    if not items or bad:
        raise ConfigError(f"{label} harus subset dari {tuple(allowed)}; didapat {bad or items}")
    return items


def _fmt_utc(ms: int | None) -> str:
    if ms is None:
        return "-"
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")


def cmd_doctor(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    now_utc = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    budget_pct = 100.0 * DEFAULT_WEIGHT_PER_MIN / IP_RATE_LIMIT_PER_MIN
    report: dict[str, object] = {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "utc_time": now_utc,
        "rate_limit_budget": {
            "configured_per_min": DEFAULT_WEIGHT_PER_MIN,
            "ip_limit_per_min": IP_RATE_LIMIT_PER_MIN,
            "share_pct": round(budget_pct, 1),
        },
        "repo_root": str(root),
    }
    errors: list[dict[str, str]] = []
    lines = [
        f"Python      : {report['python']}",
        f"SQLite      : {report['sqlite']}",
        f"Waktu UTC   : {now_utc}",
        f"Batas API   : {DEFAULT_WEIGHT_PER_MIN:.0f}/{IP_RATE_LIMIT_PER_MIN:.0f} "
        f"bobot/menit ({budget_pct:.1f}%, di bawah 50%)",
    ]

    cfg_path = Path(args.config)
    try:
        parse_config(cfg_path.read_text(encoding="utf-8"))
        report["config"] = "ok"
        lines.append(f"Konfigurasi : valid ({cfg_path})")
    except FileNotFoundError:
        report["config"] = "missing"
        errors.append({"code": "CONFIG_INVALID", "detail": f"file not found: {cfg_path}"})
        lines.append(f"Konfigurasi : file tidak ditemukan ({cfg_path})")
    except ConfigError as exc:
        report["config"] = "invalid"
        errors.append({"code": "CONFIG_INVALID", "detail": str(exc)})
        lines.append(f"Konfigurasi : TIDAK VALID ({cfg_path}): {exc}")

    db_path = Path(args.db)
    if db_path.exists():
        try:
            con = connect(str(db_path))
            try:
                init_journal(con)
                mode = con.execute("PRAGMA journal_mode").fetchone()[0]
                c_rows = con.execute("SELECT COUNT(*) FROM candles").fetchone()[0]
                f_rows = con.execute("SELECT COUNT(*) FROM funding").fetchone()[0]
                hb_ms = latest_heartbeat_ms(con) if getattr(args, "heartbeat", False) else None
            finally:
                con.close()
            report["db"] = {
                "path": str(db_path),
                "journal_mode": mode,
                "candles": c_rows,
                "funding": f_rows,
            }
            lines.append(
                f"Database    : {db_path} (mode={mode}, candle={c_rows}, funding={f_rows})"
            )
            if getattr(args, "heartbeat", False):
                now_ms = int(datetime.now(UTC).timestamp() * 1000)
                max_age = float(getattr(args, "max_heartbeat_age_s", 7200))
                if hb_ms is None:
                    errors.append({"code": "HEARTBEAT_STALE", "detail": "no heartbeat recorded"})
                    lines.append("Heartbeat   : TIDAK ADA (belum pernah tercatat)")
                else:
                    age_s = max(0.0, (now_ms - hb_ms) / 1000.0)
                    report["heartbeat"] = {"last_ms": hb_ms, "age_s": round(age_s, 1)}
                    if age_s > max_age:
                        errors.append(
                            {
                                "code": "HEARTBEAT_STALE",
                                "detail": f"last heartbeat {age_s:.0f}s ago > {max_age:.0f}s",
                            }
                        )
                        lines.append(
                            f"Heartbeat   : BASI ({age_s:.0f} detik lalu > batas {max_age:.0f}s)"
                        )
                    else:
                        lines.append(f"Heartbeat   : segar ({age_s:.0f} detik lalu)")
        except sqlite3.Error as exc:
            report["db"] = {"path": str(db_path), "error": str(exc)}
            errors.append({"code": "DB_ERROR", "detail": str(exc)})
            lines.append(f"Database    : GAGAL ({db_path}): {exc}")
    else:
        report["db"] = {"path": str(db_path), "exists": False}
        lines.append(f"Database    : belum ada ({db_path})")
        if getattr(args, "heartbeat", False):
            errors.append({"code": "HEARTBEAT_STALE", "detail": f"db missing: {db_path}"})
            lines.append("Heartbeat   : GAGAL (database belum ada)")

    findings = scan_secrets(root)
    report["secret_findings"] = [f.__dict__ for f in findings]
    if findings:
        for f in findings:
            errors.append(
                {"code": "SECRET_FOUND", "detail": f"{f.path}:{f.line} variable {f.name}"}
            )
        lines.append(f"Pindai rahasia: DITEMUKAN {len(findings)} kemungkinan kunci privat:")
        lines += [
            f"  - {f.path}:{f.line} variabel {f.name} (nilai tidak ditampilkan)" for f in findings
        ]
        lines.append("  Pindahkan rahasia ke variabel lingkungan atau file chmod 600 di luar repo.")
    else:
        lines.append("Pindai rahasia: bersih")

    report["errors"] = errors
    report["ok"] = not errors
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("\n".join(lines))
        print("Status      : " + ("OK" if not errors else "GAGAL, perbaiki masalah di atas"))
    return EXIT_OK if not errors else EXIT_RUNTIME


def cmd_collect(args: argparse.Namespace) -> int:
    try:
        coins = _parse_csv(args.coins, ALLOWED_COINS, "coins")
        intervals = _parse_csv(args.intervals, tuple(INTERVAL_MS), "intervals")
        if args.weight_per_min <= 0 or args.weight_per_min > IP_RATE_LIMIT_PER_MIN:
            raise ConfigError(f"weight_per_min harus dalam (0, {IP_RATE_LIMIT_PER_MIN:.0f}]")
        if args.funding_days < 0:
            raise ConfigError("funding_days harus >= 0")
    except ConfigError as exc:
        if args.json:
            print(
                json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": str(exc)}})
            )
        else:
            print(f"Input tidak valid: {exc}", file=sys.stderr)
        return EXIT_USAGE

    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    url = TESTNET_URL if args.testnet else MAINNET_URL
    limiter = RateLimiter(args.weight_per_min)
    client = InfoClient(urllib_transport(url, timeout=30.0), limiter=limiter)

    con = connect(str(db_path))
    try:
        col = Collector(con, client, limiter=limiter)
        summary = col.collect_all(
            coins,
            intervals,
            funding_days=args.funding_days,
            backfill_earlier_funding=args.backfill_earlier_funding,
        )
        c_total = con.execute("SELECT COUNT(*) FROM candles").fetchone()[0]
        f_total = con.execute("SELECT COUNT(*) FROM funding").fetchone()[0]
    except ParseError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "PARSE_FAILED", "detail": str(exc)}}))
        else:
            print(f"Gagal mem-parsing respons API: {exc}", file=sys.stderr)
        return EXIT_RUNTIME
    except RuntimeError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "API_FAILED", "detail": str(exc)}}))
        else:
            print(f"Permintaan API gagal: {exc}", file=sys.stderr)
        return EXIT_RUNTIME
    finally:
        con.close()

    result = {
        "ok": True,
        "network": "testnet" if args.testnet else "mainnet",
        "db": str(db_path),
        "candles_written": summary["candles_written"],
        "funding_written": summary["funding_written"],
        "db_totals": {"candles": c_total, "funding": f_total},
        "weight_used": summary["weight_used"],
        "weight_per_min_limit": args.weight_per_min,
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Koleksi selesai ({result['network']}) -> {db_path}")
        print(f"  Candle ditulis : {summary['candles_written']}")
        print(f"  Funding ditulis: {summary['funding_written']}")
        print(f"  Total di DB    : {c_total} candle, {f_total} funding")
        print(
            f"  Bobot API      : {summary['weight_used']} "
            f"(batas {args.weight_per_min:.0f}/{IP_RATE_LIMIT_PER_MIN:.0f} per menit)"
        )
    return EXIT_OK


def cmd_gaps(args: argparse.Namespace) -> int:
    try:
        if args.coin and args.coin not in ALLOWED_COINS:
            raise ConfigError(f"coin harus salah satu dari {ALLOWED_COINS}")
        if args.interval and args.interval not in INTERVAL_MS:
            raise ConfigError(f"interval harus salah satu dari {tuple(INTERVAL_MS)}")
    except ConfigError as exc:
        if args.json:
            print(
                json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": str(exc)}})
            )
        else:
            print(f"Input tidak valid: {exc}", file=sys.stderr)
        return EXIT_USAGE

    db_path = Path(args.db)
    if not db_path.exists():
        msg = f"database tidak ditemukan: {db_path}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "DB_MISSING", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_RUNTIME

    con = connect(str(db_path))
    try:
        series = list_series(con)
        if args.coin:
            series = [(c, iv) for c, iv in series if c == args.coin]
        if args.interval:
            series = [(c, iv) for c, iv in series if iv == args.interval]
        reports = [check_gaps(con, c, iv) for c, iv in series]
    finally:
        con.close()

    total_gaps = sum(len(r.gaps) for r in reports)
    if args.json:
        payload = {
            "ok": True,
            "db": str(db_path),
            "total_gaps": total_gaps,
            "series": [
                {
                    "coin": r.coin,
                    "interval": r.interval,
                    "count": r.count,
                    "first_t": r.first_t,
                    "last_t": r.last_t,
                    "gaps": [{"from_t": a, "to_t": b, "missing_bars": m} for a, b, m in r.gaps],
                }
                for r in reports
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        if not reports:
            print(f"Tidak ada data candle di {db_path}.")
            return EXIT_OK
        for r in reports:
            status = "0 celah" if not r.gaps else f"{len(r.gaps)} celah"
            print(
                f"{r.coin:4s} {r.interval:3s} | {r.count:5d} bar | "
                f"{_fmt_utc(r.first_t)} .. {_fmt_utc(r.last_t)} | {status}"
            )
            for a, b, m in r.gaps:
                print(f"  - hilang {m} bar antara {_fmt_utc(a)} dan {_fmt_utc(b)}")
        print(f"Total celah: {total_gaps}")
    return EXIT_OK


def _parse_params(raw: str | None, strategy: str) -> dict[str, Any]:
    if not raw:
        return {}
    sig = inspect.signature(STRATEGIES[strategy])
    allowed = {k: v for k, v in sig.parameters.items() if k != "bars"}
    out: dict[str, Any] = {}
    for pair in raw.split(","):
        if "=" not in pair:
            raise ConfigError(f"format parameter salah (harus k=v): {pair!r}")
        k, v = (x.strip() for x in pair.split("=", 1))
        if k not in allowed:
            raise ConfigError(f"parameter tidak dikenal untuk {strategy}: {k!r}")
        default = allowed[k].default
        try:
            if isinstance(default, int) and not isinstance(default, bool):
                out[k] = int(v)
            elif isinstance(default, float):
                val = float(v)
                if not math.isfinite(val):
                    raise ValueError("non-finite")
                out[k] = val
            else:
                out[k] = v
        except ValueError as exc:
            raise ConfigError(f"nilai tidak valid untuk {k}={v!r}") from exc
    return out


def _bt_config_for(coin: str) -> BtConfig:
    sz_dec, ex_lev = COIN_META[coin]
    return BtConfig(sz_decimals=sz_dec, exchange_max_leverage=ex_lev)


def cmd_backtest(args: argparse.Namespace) -> int:
    try:
        if args.strategy not in STRATEGIES:
            raise ConfigError(f"strategy harus salah satu dari {tuple(STRATEGIES)}")
        if args.coin not in ALLOWED_COINS:
            raise ConfigError(f"coin harus salah satu dari {ALLOWED_COINS}")
        if args.interval not in INTERVAL_MS:
            raise ConfigError(f"interval harus salah satu dari {tuple(INTERVAL_MS)}")
        params = _parse_params(args.params, args.strategy)
    except ConfigError as exc:
        if args.json:
            print(
                json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": str(exc)}})
            )
        else:
            print(f"Input tidak valid: {exc}", file=sys.stderr)
        return EXIT_USAGE

    db_path = Path(args.db)
    if not db_path.exists():
        msg = f"database tidak ditemukan: {db_path}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "DB_MISSING", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_RUNTIME

    con = connect(str(db_path))
    try:
        bars = bars_from_db(con, args.coin, args.interval)
    finally:
        con.close()
    if len(bars) == 0:
        msg = f"tidak ada data candle untuk {args.coin} {args.interval}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "DATA_STALE", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_RUNTIME

    cfg = _bt_config_for(args.coin)
    sig = make_strategy_fn(args.strategy)(bars, params)
    res = run_backtest(bars, sig, cfg)
    s = summarize(res, cfg.equity0)
    fee_pct_eq = s.fees_usd / cfg.equity0 * 100.0
    fund_pct_eq = s.funding_usd / cfg.equity0 * 100.0

    con = connect(str(db_path))
    try:
        stored = save_backtest_run(
            con,
            strategy=args.strategy,
            coin=args.coin,
            interval=args.interval,
            params=params,
            cfg=cfg,
            bars=bars,
            res=res,
            summary=s,
            ts_ms=int(datetime.now(UTC).timestamp() * 1000),
        )
        tested_n = count_tested_combinations(con, args.coin)
    finally:
        con.close()

    if args.json:
        payload = {
            "ok": True,
            "run_id": stored.id,
            "run_hash": stored.run_hash,
            "data_fingerprint": stored.data_fingerprint,
            "git_commit": stored.git_commit,
            "tested_combinations": tested_n,
            "coin": args.coin,
            "strategy": args.strategy,
            "interval": args.interval,
            "bars": len(bars),
            "params": params,
            "rejected": res.rejected,
            "summary": s.as_dict(),
        }
        print(json.dumps(payload, indent=2))
    else:
        pf_str = "inf" if math.isinf(s.profit_factor) else f"{s.profit_factor:.2f}"
        ci_str = (
            f"[{s.expectancy_ci[0]:+.3f}, {s.expectancy_ci[1]:+.3f}]" if s.trades > 0 else "[n/a]"
        )
        print(
            f"Backtest #{stored.id} | {args.strategy} | "
            f"{args.coin} {args.interval} ({len(bars)} bar)"
        )
        print(
            f"  Run hash / data : {stored.run_hash[:12]} / "
            f"{stored.data_fingerprint[:12]} (git {stored.git_commit})"
        )
        print(f"  Kombinasi diuji : {tested_n} kombinasi unik pada {args.coin}")
        print(f"  Transaksi (n)   : {s.trades}")
        print(
            f"  Win rate        : {s.win_rate * 100:.1f}% "
            f"(95% Wilson [{s.win_rate_ci[0] * 100:.1f}%, {s.win_rate_ci[1] * 100:.1f}%])"
        )
        print(f"  Ekspektansi (R) : {s.expectancy_r:+.3f}R (95% boot {ci_str})")
        print(f"  t-stat          : {s.t_stat:+.2f}")
        print(f"  Profit factor   : {pf_str}")
        print(f"  Max drawdown    : {s.max_drawdown_pct:.2f}%")
        print(f"  Return total    : {s.total_return_pct:+.2f}%")
        print(f"  Eksposur pasar  : {s.exposure_pct:.1f}%")
        print(
            f"  Biaya / Funding : fee ${s.fees_usd:.2f} ({fee_pct_eq:.2f}% ekuitas), "
            f"funding ${s.funding_usd:.2f} ({fund_pct_eq:.2f}% ekuitas)"
        )
        print(f"  Streak rugi maks: {s.losing_streak}")
    return EXIT_OK


def cmd_walkforward(args: argparse.Namespace) -> int:
    try:
        if args.strategy not in STRATEGIES:
            raise ConfigError(f"strategy harus salah satu dari {tuple(STRATEGIES)}")
        if args.coin not in ALLOWED_COINS:
            raise ConfigError(f"coin harus salah satu dari {ALLOWED_COINS}")
        if args.interval not in INTERVAL_MS:
            raise ConfigError(f"interval harus salah satu dari {tuple(INTERVAL_MS)}")
    except ConfigError as exc:
        if args.json:
            print(
                json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": str(exc)}})
            )
        else:
            print(f"Input tidak valid: {exc}", file=sys.stderr)
        return EXIT_USAGE

    db_path = Path(args.db)
    if not db_path.exists():
        msg = f"database tidak ditemukan: {db_path}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "DB_MISSING", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_RUNTIME

    con = connect(str(db_path))
    try:
        init_journal(con)
        bars = bars_from_db(con, args.coin, args.interval)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        for p in default_grid(args.strategy):
            record_tested_combination(
                con,
                coin=args.coin,
                strategy=args.strategy,
                interval=args.interval,
                params=p,
                ts_ms=now_ms,
            )
        tested_m = count_tested_combinations(con, args.coin)
    finally:
        con.close()

    try:
        rep = evaluate_strategy(
            bars,
            coin=args.coin,
            strategy=args.strategy,
            interval=args.interval,
            cfg=_bt_config_for(args.coin),
            train=args.train,
            test=args.test,
            embargo=args.embargo,
            seed=args.seed,
            tested_combinations=tested_m,
        )
    except ValueError as exc:
        if args.json:
            print(
                json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": str(exc)}})
            )
        else:
            print(f"Parameter walk-forward tidak valid: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if args.json:
        print(json.dumps({"ok": True, "report": asdict(rep)}, indent=2))
    else:
        s = rep.oos_summary
        e5 = next(c.expectancy_r for c in rep.costs if c.label == "taker_5bps")
        ci_str = (
            f"[{s.expectancy_ci[0]:+.3f}, {s.expectancy_ci[1]:+.3f}]" if s.trades > 0 else "[n/a]"
        )
        print(
            f"Walk-forward {rep.strategy} | {rep.coin} {rep.interval} "
            f"({rep.n_folds} fold, {rep.oos_bars} bar OOS, grid={rep.grid_size})"
        )
        print(f"  Transaksi OOS (n) : {s.trades}")
        print(
            f"  Win rate OOS      : {s.win_rate * 100:.1f}% "
            f"(95% Wilson [{s.win_rate_ci[0] * 100:.1f}%, {s.win_rate_ci[1] * 100:.1f}%])"
        )
        print(
            f"  Ekspektansi OOS   : {s.expectancy_r:+.3f}R (95% boot {ci_str}), t={s.t_stat:+.2f}"
        )
        print(f"  Sensitivitas 5bps : {e5:+.3f}R")
        print(
            f"  Baseline          : B&H {rep.buy_hold_pct:+.1f}%, "
            f"coin-flip p95={rep.coin_flip.p95_r:+.3f}R (n_reps={rep.coin_flip.n_reps})"
        )
        print(f"  Putusan (verdict) : {rep.verdict}")
    return EXIT_OK


def cmd_results(args: argparse.Namespace) -> int:
    if args.interval not in INTERVAL_MS:
        print(f"interval harus salah satu dari {tuple(INTERVAL_MS)}", file=sys.stderr)
        return EXIT_USAGE
    db_path = Path(args.db)
    if not db_path.exists():
        print(f"database tidak ditemukan: {db_path}", file=sys.stderr)
        return EXIT_RUNTIME

    con = connect(str(db_path))
    reports = []
    try:
        init_journal(con)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        for coin in ALLOWED_COINS:
            bars = bars_from_db(con, coin, args.interval)
            if len(bars) == 0:
                continue
            for strategy in ("donchian", "rsi_reversion"):
                for p in default_grid(strategy):
                    record_tested_combination(
                        con,
                        coin=coin,
                        strategy=strategy,
                        interval=args.interval,
                        params=p,
                        ts_ms=now_ms,
                    )
            tested_m = count_tested_combinations(con, coin)
            cfg = _bt_config_for(coin)
            for strategy in ("donchian", "rsi_reversion"):
                rep = evaluate_strategy(
                    bars,
                    coin=coin,
                    strategy=strategy,
                    interval=args.interval,
                    cfg=cfg,
                    train=args.train,
                    test=args.test,
                    embargo=args.embargo,
                    seed=args.seed,
                    tested_combinations=tested_m,
                )
                reports.append(rep)
    except ValueError as exc:
        print(f"Gagal membuat laporan: {exc}", file=sys.stderr)
        return EXIT_USAGE
    finally:
        con.close()

    md = render_results_markdown(
        reports,
        interval=args.interval,
        train=args.train,
        test=args.test,
        embargo=args.embargo,
        seed=args.seed,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8", newline="\n")
    supported = sum(1 for r in reports if r.verdict == "edge supported")
    print(f"Laporan ditulis ke {out_path} ({len(reports)} evaluasi, edge supported={supported})")
    return EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config)
    try:
        cfg = parse_config(cfg_path.read_text(encoding="utf-8"))
        if args.strategy not in STRATEGIES:
            raise ConfigError(f"strategy harus salah satu dari {tuple(STRATEGIES)}")
    except (FileNotFoundError, ConfigError) as exc:
        if args.json:
            print(
                json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": str(exc)}})
            )
        else:
            print(f"Konfigurasi tidak valid: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if cfg.mode == "live" and not live_allowed(cfg, os.environ):
        msg = "mode live ditolak: butuh confirm_live=true dan SAUH_LIVE=1 (D9)"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "LIVE_NOT_CONFIRMED", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_USAGE

    if cfg.mode in ("testnet", "live"):
        api_key = os.environ.get("HL_API_WALLET_PRIVATE_KEY", "")
        account_addr = os.environ.get("HL_ACCOUNT_ADDRESS", "")
        if not api_key or not account_addr:
            msg = "HL_API_WALLET_PRIVATE_KEY dan HL_ACCOUNT_ADDRESS harus disetel di lingkungan"
            if args.json:
                print(json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": msg}}))
            else:
                print(msg, file=sys.stderr)
            return EXIT_USAGE
        db_path = Path(args.db)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = connect(str(db_path))
        try:
            gw = HyperliquidSDKGateway(
                api_private_key=api_key,
                account_address=account_addr,
                testnet=(cfg.mode == "testnet"),
            )
            exe = Executor(con, cfg, gw, env=os.environ)
            unresolved = exe.reconcile_startup()
            if unresolved:
                msg = f"ketidakcocokan rekonsiliasi: {unresolved}"
                if args.json:
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "error": {"code": "RECONCILE_MISMATCH", "detail": msg},
                                "unresolved": unresolved,
                            }
                        )
                    )
                else:
                    print(f"BERHENTI (D13) — {msg}", file=sys.stderr)
                return EXIT_RUNTIME
            exe.refresh_deadman()
            if args.json:
                print(json.dumps({"ok": True, "mode": cfg.mode, "reconcile": "clean"}))
            else:
                print(f"Rekonsiliasi {cfg.mode} bersih; schedule_cancel aktif.")
        except LiveGateError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_USAGE
        finally:
            con.close()
        return EXIT_OK

    if cfg.mode != "paper":
        msg = f"mode {cfg.mode!r} tidak didukung oleh `sauh run`"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_USAGE

    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = connect(str(db_path))
    init_journal(con)
    client: InfoClient | None = None
    mid_fn = None
    if not args.offline:
        limiter = RateLimiter(DEFAULT_WEIGHT_PER_MIN)
        transport = urllib_transport(MAINNET_URL, timeout=30.0)
        client = InfoClient(transport, limiter=limiter)

        def _fetch_mid(coin: str) -> float | None:
            limiter.acquire(2.0)
            mids = transport({"type": "allMids"})
            if isinstance(mids, dict) and coin in mids:
                return float(mids[coin])
            return None

        mid_fn = _fetch_mid

    try:
        engine = PaperEngine(con, cfg, client=client, strategy=args.strategy, mid_provider=mid_fn)
        if args.once:
            cyc = engine.step()
            if args.json:
                print(json.dumps({"ok": True, "cycle": asdict(cyc)}, indent=2))
            else:
                print(
                    f"Siklus paper selesai | ekuitas=${cyc.equity:.2f} "
                    f"posisi={cyc.open_positions} masuk={cyc.entries} keluar={cyc.exits} "
                    f"kill_switch={'AKTIF' if cyc.killed else 'mati'}"
                )
        else:
            engine.run_forever()
    except KeyboardInterrupt:
        print("Dihentikan oleh operator.")
    finally:
        con.close()
    return EXIT_OK


def cmd_report(args: argparse.Namespace) -> int:
    day = args.day or datetime.now(UTC).strftime("%Y-%m-%d")
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        msg = f"format tanggal harus YYYY-MM-DD, didapat {day!r}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_USAGE

    db_path = Path(args.db)
    if not db_path.exists():
        msg = f"database tidak ditemukan: {db_path}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "DB_MISSING", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_RUNTIME

    con = connect(str(db_path))
    try:
        init_journal(con)
        rep = build_daily_report(con, day, mode=args.mode)
    finally:
        con.close()

    if args.json:
        print(json.dumps({"ok": True, "report": asdict(rep)}, indent=2))
    else:
        print(format_daily_report_id(rep))
    return EXIT_OK


def cmd_flatten(args: argparse.Namespace) -> int:
    if not args.confirm:
        msg = "flatten dibatalkan: tambahkan --confirm untuk menutup semua posisi reduce-only"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_USAGE
    try:
        cfg = parse_config(Path(args.config).read_text(encoding="utf-8"))
    except (FileNotFoundError, ConfigError) as exc:
        if args.json:
            print(
                json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": str(exc)}})
            )
        else:
            print(f"Konfigurasi tidak valid: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if cfg.mode == "live" and not live_allowed(cfg, os.environ):
        msg = "flatten live ditolak: butuh confirm_live=true dan SAUH_LIVE=1 (D9)"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "LIVE_NOT_CONFIRMED", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_USAGE

    api_key = os.environ.get("HL_API_WALLET_PRIVATE_KEY", "")
    account_addr = os.environ.get("HL_ACCOUNT_ADDRESS", "")
    if not api_key or not account_addr:
        msg = "HL_API_WALLET_PRIVATE_KEY dan HL_ACCOUNT_ADDRESS harus disetel di lingkungan"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_USAGE

    con = connect(str(Path(args.db)))
    try:
        gw = HyperliquidSDKGateway(
            api_private_key=api_key,
            account_address=account_addr,
            testnet=(cfg.mode == "testnet"),
        )
        exe = Executor(con, cfg, gw, env=os.environ)
        res = exe.flatten_all({c: COIN_META[c][0] for c in COIN_META})
    finally:
        con.close()

    if args.json:
        print(json.dumps({"ok": True, **res}, indent=2))
    else:
        print(
            f"Flatten selesai: dibatalkan={res['cancelled']} order, "
            f"ditutup={list(res['flattened'])}"
        )
    return EXIT_OK


def cmd_drift(args: argparse.Namespace) -> int:
    try:
        if args.strategy not in STRATEGIES:
            raise ConfigError(f"strategy harus salah satu dari {tuple(STRATEGIES)}")
        if args.coin not in ALLOWED_COINS:
            raise ConfigError(f"coin harus salah satu dari {ALLOWED_COINS}")
        if args.interval not in INTERVAL_MS:
            raise ConfigError(f"interval harus salah satu dari {tuple(INTERVAL_MS)}")
    except ConfigError as exc:
        if args.json:
            print(
                json.dumps({"ok": False, "error": {"code": "CONFIG_INVALID", "detail": str(exc)}})
            )
        else:
            print(f"Input tidak valid: {exc}", file=sys.stderr)
        return EXIT_USAGE

    db_path = Path(args.db)
    if not db_path.exists():
        msg = f"database tidak ditemukan: {db_path}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "DB_MISSING", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_RUNTIME

    con = connect(str(db_path))
    try:
        init_journal(con)
        bars = bars_from_db(con, args.coin, args.interval)
        cfg = _bt_config_for(args.coin)
        if len(bars) > 0:
            bt_res = run_backtest(bars, make_strategy_fn(args.strategy)(bars, {}), cfg)
            bt_sum = summarize(bt_res, cfg.equity0)
        else:
            bt_sum = summarize(
                run_backtest(bars, make_strategy_fn(args.strategy)(bars, {}), cfg), cfg.equity0
            )
        drift = compute_drift(
            con,
            mode=args.mode,
            coin=args.coin,
            strategy=args.strategy,
            bt_summary=bt_sum,
            min_trades=args.min_trades,
        )
    finally:
        con.close()

    if args.json:
        print(json.dumps({"ok": True, "drift": asdict(drift)}, indent=2))
    else:
        print(f"Laporan Drift ({drift.mode} vs backtest) | {drift.coin} {drift.strategy}")
        print(
            f"  Aktual (n={drift.live_n})  : R={drift.live_mean_r:+.3f}R, "
            f"WR={drift.live_win_rate * 100:.1f}% "
            f"[{drift.live_win_rate_ci[0] * 100:.1f}%, {drift.live_win_rate_ci[1] * 100:.1f}%], "
            f"fee rata2=${drift.live_avg_fee_usd:.2f}"
        )
        print(
            f"  Backtest (n={drift.bt_n}): R={drift.bt_expectancy_r:+.3f}R "
            f"[{drift.bt_expectancy_ci[0]:+.3f}, {drift.bt_expectancy_ci[1]:+.3f}]"
        )
        print(f"  Status          : {drift.status} — {drift.detail}")
    return EXIT_OK


def cmd_backup(args: argparse.Namespace) -> int:
    src = Path(args.db)
    if not src.exists():
        print(f"database tidak ditemukan: {src}", file=sys.stderr)
        return EXIT_RUNTIME
    dst = backup_db(src, Path(args.out))
    print(f"Backup SQLite selesai: {src} -> {dst} ({dst.stat().st_size} byte)")
    return EXIT_OK


def cmd_runs(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if not db_path.exists():
        msg = f"database tidak ditemukan: {db_path}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "DB_MISSING", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_RUNTIME
    con = connect(str(db_path))
    try:
        runs = list_backtest_runs(con, coin=args.coin, strategy=args.strategy, limit=args.limit)
        combos = {c: count_tested_combinations(con, c) for c in ALLOWED_COINS}
    finally:
        con.close()

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "tested_combinations": combos,
                    "runs": [asdict(r) for r in runs],
                },
                indent=2,
            )
        )
    else:
        if not runs:
            print(f"Belum ada run backtest tersimpan di {db_path}.")
        else:
            print(
                f"{'ID':>4s} | {'Waktu UTC':16s} | {'Koin':4s} | {'Strategi':13s} | "
                f"{'Int':3s} | {'n':>4s} | {'E[R]':>7s} | {'t':>6s} | {'DD%':>5s} | {'Hash':10s}"
            )
            for r in runs:
                s = r.summary
                print(
                    f"{r.id:4d} | {_fmt_utc(r.created_at_ms)[:16]:16s} | {r.coin:4s} | "
                    f"{r.strategy:13s} | {r.interval:3s} | {int(s['trades']):4d} | "
                    f"{float(s['expectancy_r']):+7.3f} | {float(s['t_stat']):+6.2f} | "
                    f"{float(s['max_drawdown_pct']):5.1f} | {r.run_hash[:10]:10s}"
                )
        print(f"Kombinasi unik diuji per koin: {combos}")
    return EXIT_OK


def cmd_compare(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if not db_path.exists():
        msg = f"database tidak ditemukan: {db_path}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "DB_MISSING", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_RUNTIME
    con = connect(str(db_path))
    try:
        a = load_backtest_run(con, args.id_a)
        b = load_backtest_run(con, args.id_b)
    finally:
        con.close()
    if a is None or b is None:
        missing = [i for i, r in ((args.id_a, a), (args.id_b, b)) if r is None]
        msg = f"run tidak ditemukan: {missing}"
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "RUN_NOT_FOUND", "detail": msg}}))
        else:
            print(msg, file=sys.stderr)
        return EXIT_RUNTIME

    sa, sb = a.meta.summary, b.meta.summary
    same_data = a.meta.data_fingerprint == b.meta.data_fingerprint
    same_hash = a.meta.run_hash == b.meta.run_hash
    deltas = {
        "trades": int(sb["trades"]) - int(sa["trades"]),
        "expectancy_r": round(float(sb["expectancy_r"]) - float(sa["expectancy_r"]), 6),
        "t_stat": round(float(sb["t_stat"]) - float(sa["t_stat"]), 4),
        "max_drawdown_pct": round(float(sb["max_drawdown_pct"]) - float(sa["max_drawdown_pct"]), 4),
        "total_return_pct": round(float(sb["total_return_pct"]) - float(sa["total_return_pct"]), 4),
    }
    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "run_a": asdict(a.meta),
                    "run_b": asdict(b.meta),
                    "same_data_fingerprint": same_data,
                    "same_run_hash": same_hash,
                    "trades_loaded": {"a": len(a.trades), "b": len(b.trades)},
                    "equity_points_loaded": {"a": len(a.equity), "b": len(b.equity)},
                    "deltas_b_minus_a": deltas,
                },
                indent=2,
            )
        )
    else:
        print(
            f"Perbandingan Run #{a.meta.id} vs Run #{b.meta.id} (dibuka dari SQLite tanpa re-run)"
        )
        print(
            f"  Run A : {a.meta.coin} {a.meta.strategy} {a.meta.interval} params={a.meta.params} "
            f"git={a.meta.git_commit} hash={a.meta.run_hash[:12]}"
        )
        print(
            f"  Run B : {b.meta.coin} {b.meta.strategy} {b.meta.interval} params={b.meta.params} "
            f"git={b.meta.git_commit} hash={b.meta.run_hash[:12]}"
        )
        print(f"  Fingerprint data sama : {'YA' if same_data else 'TIDAK'}")
        print(f"  Run hash identik      : {'YA' if same_hash else 'TIDAK'}")
        print(
            f"  Transaksi (n)         : {sa['trades']} vs {sb['trades']} "
            f"(delta {deltas['trades']:+d})"
        )
        print(
            f"  Ekspektansi (R)       : {float(sa['expectancy_r']):+.3f} vs "
            f"{float(sb['expectancy_r']):+.3f} (delta {deltas['expectancy_r']:+.3f})"
        )
        print(
            f"  t-stat                : {float(sa['t_stat']):+.2f} vs "
            f"{float(sb['t_stat']):+.2f} (delta {deltas['t_stat']:+.2f})"
        )
        print(
            f"  Max drawdown (%)      : {float(sa['max_drawdown_pct']):.2f}% vs "
            f"{float(sb['max_drawdown_pct']):.2f}% (delta {deltas['max_drawdown_pct']:+.2f}%)"
        )
        print(
            f"  Return total (%)      : {float(sa['total_return_pct']):+.2f}% vs "
            f"{float(sb['total_return_pct']):+.2f}% (delta {deltas['total_return_pct']:+.2f}%)"
        )
        print(
            f"  Baris dimuat (trades/equity): A={len(a.trades)}/{len(a.equity)}, "
            f"B={len(b.trades)}/{len(b.equity)}"
        )
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sauh", description="Sauh: riset dan eksekusi perp Hyperliquid"
    )
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("doctor", help="periksa lingkungan, konfigurasi, dan kebocoran rahasia")
    d.add_argument("--config", default=str(REPO_ROOT / "config" / "sauh.example.toml"))
    d.add_argument("--db", default=str(DEFAULT_DB))
    d.add_argument("--root", default=str(REPO_ROOT), help="direktori yang dipindai")
    d.add_argument("--heartbeat", action="store_true", help="periksa kesegaran heartbeat daemon")
    d.add_argument("--max-heartbeat-age-s", type=float, default=7200.0)
    d.add_argument("--json", action="store_true")
    d.set_defaults(func=cmd_doctor)

    c = sub.add_parser("collect", help="unduh dan perbarui candle serta funding ke SQLite")
    c.add_argument("--coins", default=",".join(ALLOWED_COINS))
    c.add_argument("--intervals", default="1h,4h,1d")
    c.add_argument("--db", default=str(DEFAULT_DB))
    c.add_argument("--testnet", action="store_true")
    c.add_argument("--funding-days", type=int, default=DEFAULT_FUNDING_DAYS)
    c.add_argument(
        "--backfill-earlier-funding",
        action="store_true",
        help="juga ambil funding yang lebih lama dari data funding paling awal di DB",
    )
    c.add_argument("--weight-per-min", type=float, default=DEFAULT_WEIGHT_PER_MIN)
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_collect)

    g = sub.add_parser("gaps", help="laporkan bar yang hilang di database")
    g.add_argument("--db", default=str(DEFAULT_DB))
    g.add_argument("--coin", default=None)
    g.add_argument("--interval", default=None)
    g.add_argument("--json", action="store_true")
    g.set_defaults(func=cmd_gaps)

    b = sub.add_parser("backtest", help="jalankan satu backtest dengan ringkasan statistik")
    b.add_argument("--strategy", required=True)
    b.add_argument("--coin", required=True)
    b.add_argument("--interval", default="1h")
    b.add_argument("--params", default=None, help="contoh: entry_n=20,exit_n=10,atr_mult=2.0")
    b.add_argument("--db", default=str(DEFAULT_DB))
    b.add_argument("--json", action="store_true")
    b.set_defaults(func=cmd_backtest)

    w = sub.add_parser("walkforward", help="evaluasi out-of-sample walk-forward dengan embargo")
    w.add_argument("--strategy", required=True)
    w.add_argument("--coin", required=True)
    w.add_argument("--interval", default="1h")
    w.add_argument("--train", type=int, default=1500)
    w.add_argument("--test", type=int, default=500)
    w.add_argument("--embargo", type=int, default=48)
    w.add_argument("--seed", type=int, default=7)
    w.add_argument("--db", default=str(DEFAULT_DB))
    w.add_argument("--json", action="store_true")
    w.set_defaults(func=cmd_walkforward)

    r = sub.add_parser("results", help="hasilkan docs/RESULTS.md secara deterministik")
    r.add_argument("--interval", default="1h")
    r.add_argument("--train", type=int, default=1500)
    r.add_argument("--test", type=int, default=500)
    r.add_argument("--embargo", type=int, default=48)
    r.add_argument("--seed", type=int, default=7)
    r.add_argument("--db", default=str(DEFAULT_DB))
    r.add_argument("--out", default=str(REPO_ROOT / "docs" / "RESULTS.md"))
    r.set_defaults(func=cmd_results)

    run_p = sub.add_parser("run", help="jalankan daemon trading (paper, testnet, atau live)")
    run_p.add_argument("--config", required=True)
    run_p.add_argument("--db", default=str(DEFAULT_DB))
    run_p.add_argument("--strategy", default="donchian")
    run_p.add_argument("--once", action="store_true", help="jalankan satu siklus lalu keluar")
    run_p.add_argument("--offline", action="store_true", help="gunakan data DB lokal tanpa fetch")
    run_p.add_argument("--json", action="store_true")
    run_p.set_defaults(func=cmd_run)

    rep_p = sub.add_parser("report", help="laporan harian dalam bahasa Indonesia")
    rep_p.add_argument("--day", default=None, help="tanggal UTC YYYY-MM-DD (default hari ini)")
    rep_p.add_argument("--mode", default="paper")
    rep_p.add_argument("--db", default=str(DEFAULT_DB))
    rep_p.add_argument("--json", action="store_true")
    rep_p.set_defaults(func=cmd_report)

    fl_p = sub.add_parser("flatten", help="tutup semua posisi reduce-only dan batalkan semua order")
    fl_p.add_argument("--config", default=str(REPO_ROOT / "config" / "sauh.example.toml"))
    fl_p.add_argument("--db", default=str(DEFAULT_DB))
    fl_p.add_argument("--confirm", action="store_true")
    fl_p.add_argument("--json", action="store_true")
    fl_p.set_defaults(func=cmd_flatten)

    dr_p = sub.add_parser("drift", help="bandingkan performa aktual dengan distribusi backtest")
    dr_p.add_argument("--mode", default="paper")
    dr_p.add_argument("--strategy", default="donchian")
    dr_p.add_argument("--coin", default="SOL")
    dr_p.add_argument("--interval", default="1h")
    dr_p.add_argument("--min-trades", type=int, default=20)
    dr_p.add_argument("--db", default=str(DEFAULT_DB))
    dr_p.add_argument("--json", action="store_true")
    dr_p.set_defaults(func=cmd_drift)

    bk_p = sub.add_parser("backup", help="salin database SQLite secara aman (.backup API)")
    bk_p.add_argument("--db", default=str(DEFAULT_DB))
    bk_p.add_argument("--out", required=True)
    bk_p.set_defaults(func=cmd_backup)

    runs_p = sub.add_parser("runs", help="daftar run backtest tersimpan di SQLite")
    runs_p.add_argument("--db", default=str(DEFAULT_DB))
    runs_p.add_argument("--coin", default=None)
    runs_p.add_argument("--strategy", default=None)
    runs_p.add_argument("--limit", type=int, default=20)
    runs_p.add_argument("--json", action="store_true")
    runs_p.set_defaults(func=cmd_runs)

    cmp_p = sub.add_parser("compare", help="bandingkan dua run backtest tersimpan tanpa re-run")
    cmp_p.add_argument("id_a", type=int)
    cmp_p.add_argument("id_b", type=int)
    cmp_p.add_argument("--db", default=str(DEFAULT_DB))
    cmp_p.add_argument("--json", action="store_true")
    cmp_p.set_defaults(func=cmd_compare)

    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code not in (0, None) else EXIT_OK
    rc: int = args.func(args)
    return rc


if __name__ == "__main__":
    sys.exit(main())
