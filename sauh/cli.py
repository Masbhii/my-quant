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
from pathlib import Path

from sauh.config import ConfigError, parse_config

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_USAGE = 2

REPO_ROOT = Path(__file__).resolve().parent.parent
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


def cmd_doctor(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    report: dict[str, object] = {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "repo_root": str(root),
    }
    errors: list[dict[str, str]] = []
    lines = [
        f"Python      : {report['python']}",
        f"SQLite      : {report['sqlite']}",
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sauh", description="Sauh: riset dan eksekusi perp Hyperliquid"
    )
    sub = p.add_subparsers(dest="command", required=True)
    d = sub.add_parser("doctor", help="periksa lingkungan, konfigurasi, dan kebocoran rahasia")
    d.add_argument("--config", default=str(REPO_ROOT / "config" / "sauh.example.toml"))
    d.add_argument("--root", default=str(REPO_ROOT), help="direktori yang dipindai")
    d.add_argument("--json", action="store_true")
    d.set_defaults(func=cmd_doctor)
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
