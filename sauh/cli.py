"""Command-line entry point. Exit codes: 0 ok, 1 runtime failure, 2 usage or validation error.

Operator-facing text is Indonesian; machine output (``--json``) uses stable English error codes
(Appendix A). Secret values are never printed: findings report only file, line and variable name.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sauh.collector import (
    DEFAULT_FUNDING_DAYS,
    DEFAULT_WEIGHT_PER_MIN,
    IP_RATE_LIMIT_PER_MIN,
    Collector,
    check_gaps,
)
from sauh.config import ALLOWED_COINS, ConfigError, parse_config
from sauh.hl_info import (
    INTERVAL_MS,
    MAINNET_URL,
    TESTNET_URL,
    InfoClient,
    ParseError,
    RateLimiter,
    urllib_transport,
)
from sauh.store import connect, list_series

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
                mode = con.execute("PRAGMA journal_mode").fetchone()[0]
                c_rows = con.execute("SELECT COUNT(*) FROM candles").fetchone()[0]
                f_rows = con.execute("SELECT COUNT(*) FROM funding").fetchone()[0]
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
        except sqlite3.Error as exc:
            report["db"] = {"path": str(db_path), "error": str(exc)}
            errors.append({"code": "DB_ERROR", "detail": str(exc)})
            lines.append(f"Database    : GAGAL ({db_path}): {exc}")
    else:
        report["db"] = {"path": str(db_path), "exists": False}
        lines.append(f"Database    : belum ada ({db_path})")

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
        summary = col.collect_all(coins, intervals, funding_days=args.funding_days)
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sauh", description="Sauh: riset dan eksekusi perp Hyperliquid"
    )
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("doctor", help="periksa lingkungan, konfigurasi, dan kebocoran rahasia")
    d.add_argument("--config", default=str(REPO_ROOT / "config" / "sauh.example.toml"))
    d.add_argument("--db", default=str(DEFAULT_DB))
    d.add_argument("--root", default=str(REPO_ROOT), help="direktori yang dipindai")
    d.add_argument("--json", action="store_true")
    d.set_defaults(func=cmd_doctor)

    c = sub.add_parser("collect", help="unduh dan perbarui candle serta funding ke SQLite")
    c.add_argument("--coins", default=",".join(ALLOWED_COINS))
    c.add_argument("--intervals", default="1h,4h,1d")
    c.add_argument("--db", default=str(DEFAULT_DB))
    c.add_argument("--testnet", action="store_true")
    c.add_argument("--funding-days", type=int, default=DEFAULT_FUNDING_DAYS)
    c.add_argument("--weight-per-min", type=float, default=DEFAULT_WEIGHT_PER_MIN)
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_collect)

    g = sub.add_parser("gaps", help="laporkan bar yang hilang di database")
    g.add_argument("--db", default=str(DEFAULT_DB))
    g.add_argument("--coin", default=None)
    g.add_argument("--interval", default=None)
    g.add_argument("--json", action="store_true")
    g.set_defaults(func=cmd_gaps)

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
