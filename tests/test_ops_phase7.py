"""Phase 7 tests and operational drills: JSON logging with secret redaction, Telegram notifier,
heartbeat stale alert, drift detection, and SQLite online backup/restore drill.
"""

from __future__ import annotations

import io
import json
import shutil
import time
from pathlib import Path

import pytest

from sauh.cli import EXIT_OK, EXIT_RUNTIME, main
from sauh.journal import (
    backup_db,
    compute_drift,
    init_journal,
    record_event,
    record_fill,
)
from sauh.metrics import Summary
from sauh.notify import (
    TelegramNotifier,
    configure_json_logger,
    fmt_entry,
    fmt_exit,
    fmt_kill_switch,
    fmt_reconcile_mismatch,
    fmt_stale_data,
)
from sauh.store import connect

# Built dynamically so no 64-hex literal exists in the repo.
FAKE_PRIV = "0x" + ("de" * 32)
FAKE_TG_TOKEN = "123456789:" + ("AaBbCcDdEeFfGgHhIiJjKkLl")


def test_json_logger_redacts_secrets_in_message_and_exception() -> None:
    buf = io.StringIO()
    log = configure_json_logger("sauh.test.redact", stream=buf, extra_secrets=("my-super-secret",))
    log.info("signing with %s token=%s custom=my-super-secret", FAKE_PRIV, FAKE_TG_TOKEN)
    try:
        raise RuntimeError(f"boom key={FAKE_PRIV}")
    except RuntimeError:
        log.exception("failed call")

    raw = buf.getvalue()
    assert FAKE_PRIV not in raw and FAKE_PRIV[2:] not in raw
    assert FAKE_TG_TOKEN not in raw
    assert "my-super-secret" not in raw
    lines = [json.loads(line) for line in raw.strip().splitlines()]
    assert len(lines) == 2
    assert "[REDACTED_KEY]" in lines[0]["msg"] and "[REDACTED_TOKEN]" in lines[0]["msg"]
    assert "[REDACTED_KEY]" in lines[1]["exc"]


def test_telegram_notifier_off_by_default_and_never_crashes() -> None:
    sent: list[tuple[str, dict]] = []

    def ok_transport(url: str, payload: dict) -> dict:
        sent.append((url, payload))
        return {"ok": True}

    # Off when env vars absent
    off = TelegramNotifier(env={}, transport=ok_transport)
    assert not off.enabled and off.send("halo") is False and sent == []

    # Enabled: sends Indonesian messages
    on = TelegramNotifier(
        env={"TELEGRAM_BOT_TOKEN": FAKE_TG_TOKEN, "TELEGRAM_CHAT_ID": "999"},
        transport=ok_transport,
    )
    assert on.enabled
    for msg in (
        fmt_entry("SOL", 1, 2.0, 100.0, 98.0, "paper"),
        fmt_exit("SOL", 1, 1.5, 3.0, "tp", "paper"),
        fmt_kill_switch(15.2, 200.0, 169.6, "paper"),
        fmt_stale_data("SOL", "DATA_STALE", "age 8000s", "paper"),
        fmt_reconcile_mismatch("SOL", "exchange_only", 0.0, 2.0, "testnet"),
    ):
        assert on.send(msg) is True
    assert len(sent) == 5

    # Transport failure never raises and never leaks token into logs
    buf = io.StringIO()
    log = configure_json_logger("sauh.test.tgfail", stream=buf)

    def failing_transport(_url: str, _payload: dict) -> dict:
        raise OSError(f"HTTP 500 for {FAKE_TG_TOKEN}")

    broken = TelegramNotifier(
        env={"TELEGRAM_BOT_TOKEN": FAKE_TG_TOKEN, "TELEGRAM_CHAT_ID": "999"},
        transport=failing_transport,
        logger=log,
    )
    assert broken.send("test") is False
    assert FAKE_TG_TOKEN not in buf.getvalue()


def test_heartbeat_stale_alert_drill(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "hb.db"
    cfg = tmp_path / "sauh.toml"
    cfg.write_text('[run]\nmode = "paper"\n', encoding="utf-8")
    con = connect(str(db))
    init_journal(con)
    now_ms = int(time.time() * 1000)

    # 1. Fresh heartbeat -> doctor --heartbeat passes
    record_event(con, ts_ms=now_ms - 10_000, mode="paper", kind="HEARTBEAT", detail="ok")
    con.close()
    rc = main(
        [
            "doctor",
            "--config",
            str(cfg),
            "--db",
            str(db),
            "--root",
            str(tmp_path),
            "--heartbeat",
            "--max-heartbeat-age-s",
            "60",
            "--json",
        ]
    )
    assert rc == EXIT_OK and json.loads(capsys.readouterr().out)["ok"] is True

    # 2. Stale heartbeat (stopped process: 3 hours old) -> fails with HEARTBEAT_STALE
    con = connect(str(db))
    con.execute("UPDATE events SET ts_ms=? WHERE kind='HEARTBEAT'", (now_ms - 10_800_000,))
    con.commit()
    con.close()
    rc = main(
        [
            "doctor",
            "--config",
            str(cfg),
            "--db",
            str(db),
            "--root",
            str(tmp_path),
            "--heartbeat",
            "--max-heartbeat-age-s",
            "3600",
            "--json",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == EXIT_RUNTIME and out["ok"] is False
    assert any(e["code"] == "HEARTBEAT_STALE" for e in out["errors"])


def test_drift_detection_statuses(tmp_path: Path) -> None:
    db = tmp_path / "drift.db"
    con = connect(str(db))
    init_journal(con)
    bt = Summary(
        trades=100,
        win_rate=0.50,
        win_rate_ci=(0.40, 0.60),
        expectancy_r=0.20,
        expectancy_ci=(0.05, 0.35),
        t_stat=2.4,
        profit_factor=1.5,
        max_drawdown_pct=8.0,
        total_return_pct=20.0,
        exposure_pct=40.0,
        fees_usd=5.0,
        funding_usd=0.0,
        losing_streak=4,
    )

    # 1. Too few trades -> INSUFFICIENT_DATA
    d0 = compute_drift(
        con, mode="paper", coin="SOL", strategy="donchian", bt_summary=bt, min_trades=5
    )
    assert d0.status == "INSUFFICIENT_DATA"

    # 2. 6 losing trades -> DRIFT_DETECTED (mean R = -0.8 < bt CI lo 0.05)
    for i in range(6):
        record_fill(
            con,
            ts_ms=1_700_000_000_000 + i * 1000,
            mode="paper",
            coin="SOL",
            side=1,
            size=1.0,
            fill_px=99.0,
            fee_usd=0.05,
            pnl_usd=-1.6,
            r_mult=-0.8,
            reason="stop",
        )
    d1 = compute_drift(
        con, mode="paper", coin="SOL", strategy="donchian", bt_summary=bt, min_trades=5
    )
    assert d1.status == "DRIFT_DETECTED" and d1.live_n == 6
    con.close()


def test_sqlite_online_backup_and_restore_drill(tmp_path: Path) -> None:
    src = tmp_path / "live.db"
    bak = tmp_path / "backups" / "live_backup.db"
    con = connect(str(src))
    init_journal(con)
    record_event(con, ts_ms=1_700_000_000_000, mode="paper", kind="HEARTBEAT", detail="alive")
    record_fill(
        con,
        ts_ms=1_700_000_001_000,
        mode="paper",
        coin="BTC",
        side=1,
        size=0.01,
        fill_px=50000.0,
        fee_usd=0.22,
        pnl_usd=5.0,
        r_mult=1.0,
        reason="tp",
    )
    con.close()

    # Online backup via SQLite .backup() API
    backup_db(src, bak)
    assert bak.exists() and bak.stat().st_size > 0

    # Simulate total loss of original DB, then restore from backup
    src.unlink()
    shutil.copy2(bak, src)

    restored = connect(str(src))
    assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert restored.execute("SELECT COUNT(*) FROM events WHERE kind='HEARTBEAT'").fetchone()[0] == 1
    assert restored.execute("SELECT COUNT(*) FROM fills WHERE coin='BTC'").fetchone()[0] == 1
    restored.close()
