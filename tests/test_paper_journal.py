"""Phase 5 tests and drills: paper loop, append-only journal, D14 stale/gap refusal,
forced restart safety, network outage resilience, daily loss limit, sticky kill switch,
and Indonesian daily report.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sauh.cli import EXIT_OK, EXIT_USAGE, main
from sauh.config import Config
from sauh.hl_info import HOUR_MS, InfoClient
from sauh.journal import (
    build_daily_report,
    format_daily_report_id,
    init_journal,
    load_latest_equity,
    load_open_positions,
    record_equity,
)
from sauh.notify import TelegramNotifier
from sauh.paper import PaperEngine
from sauh.store import connect, upsert_candles
from sauh.types import Candle


def _seed_breakout_bars(con, coin: str = "SOL", n: int = 35, breakout_px: float = 130.0) -> int:
    """Seed n-1 flat bars around 100 then a clear breakout bar so Donchian(20,10) fires long."""
    t0 = 1_700_000_000_000 - (1_700_000_000_000 % HOUR_MS)
    bars: list[Candle] = []
    for i in range(n - 1):
        t = t0 + i * HOUR_MS
        bars.append(Candle(coin, "1h", t, t + HOUR_MS - 1, 100.0, 101.0, 99.0, 100.0, 50.0, 10))
    last_t = t0 + (n - 1) * HOUR_MS
    bars.append(
        Candle(
            coin,
            "1h",
            last_t,
            last_t + HOUR_MS - 1,
            100.0,
            breakout_px,
            99.5,
            breakout_px,
            200.0,
            50,
        )
    )
    upsert_candles(con, bars)
    return last_t


def test_stale_data_and_gap_refusal_d14(tmp_path: Path) -> None:
    db = tmp_path / "stale.db"
    con = connect(str(db))
    last_t = _seed_breakout_bars(con, "SOL")
    cfg = Config(mode="paper", coins=("SOL",), interval="1h", equity0=200.0)

    # 1. Stale: 4 hours after last closed bar (> 2 intervals)
    eng = PaperEngine(con, cfg, strategy="donchian")
    cyc = eng.step(now_ms=last_t + 5 * HOUR_MS)
    assert cyc.entries == 0 and cyc.skipped_coins == ("SOL",)
    ev = con.execute("SELECT kind FROM events WHERE coin='SOL'").fetchall()
    assert ("DATA_STALE",) in ev

    # 2. Gap inside lookback: delete one bar in the middle
    con.execute("DELETE FROM candles WHERE coin='SOL' AND t=?", (last_t - 5 * HOUR_MS,))
    con.commit()
    cyc2 = eng.step(now_ms=last_t + HOUR_MS + 10_000)
    assert cyc2.entries == 0 and cyc2.skipped_coins == ("SOL",)
    ev2 = con.execute("SELECT kind FROM events WHERE coin='SOL'").fetchall()
    assert ("DATA_GAP",) in ev2
    con.close()


def test_forced_restart_mid_bar_no_duplicate_entry(tmp_path: Path) -> None:
    """Drill: run a cycle that opens a position, simulate crash/restart mid-bar, verify state."""
    db = tmp_path / "restart.db"
    con = connect(str(db))
    last_t = _seed_breakout_bars(con, "SOL")
    now = last_t + HOUR_MS + 5_000
    cfg = Config(mode="paper", coins=("SOL",), interval="1h", equity0=200.0)

    eng1 = PaperEngine(con, cfg, strategy="donchian", mid_provider=lambda c: 130.0)
    c1 = eng1.step(now_ms=now)
    assert c1.entries == 1 and c1.open_positions == 1
    cash_after_1 = eng1.cash
    fills_after_1 = con.execute("SELECT COUNT(*) FROM fills").fetchone()[0]

    # Simulate process restart: new PaperEngine instance from the same SQLite DB mid-bar
    eng2 = PaperEngine(con, cfg, strategy="donchian", mid_provider=lambda c: 130.0)
    assert "SOL" in eng2.positions and eng2.cash == pytest.approx(cash_after_1)
    c2 = eng2.step(now_ms=now + 60_000)
    assert c2.entries == 0 and c2.open_positions == 1
    assert con.execute("SELECT COUNT(*) FROM fills").fetchone()[0] == fills_after_1
    assert load_open_positions(con, "paper")["SOL"].size == eng1.positions["SOL"].size
    con.close()


def test_network_outage_drill_does_not_crash(tmp_path: Path) -> None:
    """Drill: API fails continuously -> logs NETWORK_ERROR + HEARTBEAT, never crashes daemon."""
    db = tmp_path / "net.db"
    con = connect(str(db))
    last_t = _seed_breakout_bars(con, "SOL")
    cfg = Config(mode="paper", coins=("SOL",), interval="1h", equity0=200.0)

    def broken_transport(_payload: dict) -> object:
        raise OSError("simulated network outage")

    client = InfoClient(broken_transport, retries=1, sleep=lambda s: None)
    eng = PaperEngine(
        con,
        cfg,
        client=client,
        clock_ms=lambda: last_t + HOUR_MS + 5_000,
        sleep_fn=lambda s: None,
    )
    cycles = eng.run_forever(max_cycles=2)
    assert cycles == 2
    kinds = {r[0] for r in con.execute("SELECT kind FROM events").fetchall()}
    assert "NETWORK_ERROR" in kinds and "HEARTBEAT" in kinds
    con.close()


def test_guard_drills_daily_loss_and_sticky_kill_switch_across_restart(tmp_path: Path) -> None:
    """Drill: daily loss blocks entries; drawdown kill switch fires and stays on across restart."""
    db = tmp_path / "guards.db"
    con = connect(str(db))
    init_journal(con)
    last_t = _seed_breakout_bars(con, "SOL")
    now = last_t + HOUR_MS + 5_000
    cfg = Config(
        mode="paper",
        coins=("SOL",),
        interval="1h",
        equity0=200.0,
        daily_loss_pct=3.0,
        max_drawdown_pct=15.0,
    )

    # 1. Simulate a 4% same-day loss (equity 192 vs day_start 200) -> daily_loss_limit blocks entry
    record_equity(
        con,
        ts_ms=now - 60_000,
        mode="paper",
        cash=192.0,
        unrealized=0.0,
        equity=192.0,
        peak=200.0,
        day_start_equity=200.0,
        killed=False,
    )
    eng1 = PaperEngine(con, cfg, strategy="donchian", mid_provider=lambda c: 130.0)
    c1 = eng1.step(now_ms=now)
    assert c1.entries == 0 and not c1.killed
    details = [r[0] for r in con.execute("SELECT detail FROM events WHERE kind='RISK_BLOCKED'")]
    assert "daily_loss_limit" in details

    # 2. Simulate a 16% drawdown (equity 168 vs peak 200) -> kill switch fires
    next_t = last_t + HOUR_MS
    upsert_candles(
        con,
        [Candle("SOL", "1h", next_t, next_t + HOUR_MS - 1, 130.0, 140.0, 129.0, 140.0, 100.0, 20)],
    )
    record_equity(
        con,
        ts_ms=next_t + HOUR_MS + 1_000,
        mode="paper",
        cash=168.0,
        unrealized=0.0,
        equity=168.0,
        peak=200.0,
        day_start_equity=200.0,
        killed=False,
    )
    eng2 = PaperEngine(con, cfg, strategy="donchian", mid_provider=lambda c: 140.0)
    c2 = eng2.step(now_ms=next_t + HOUR_MS + 5_000)
    assert c2.entries == 0 and c2.killed is True
    latest = load_latest_equity(con, "paper")
    assert latest is not None and latest.killed is True

    # 3. Restart on a NEW UTC day -> kill switch MUST stay sticky!
    eng3 = PaperEngine(con, cfg, strategy="donchian", mid_provider=lambda c: 140.0)
    assert eng3.guard.killed is True
    ok, reason = eng3.guard.allow_entry(now + 24 * HOUR_MS, 250.0, 0)
    assert not ok and reason == "kill_switch"
    con.close()


def test_daily_report_indonesian_and_cli_live_gate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "rep.db"
    con = connect(str(db))
    last_t = _seed_breakout_bars(con, "SOL")
    now = last_t + HOUR_MS + 5_000
    cfg = Config(mode="paper", coins=("SOL",), interval="1h", equity0=200.0)
    eng = PaperEngine(con, cfg, strategy="donchian", mid_provider=lambda c: 130.0)
    eng.step(now_ms=now)

    # Next bar hits stop -> closes trade and records PnL/R
    next_t = last_t + HOUR_MS
    upsert_candles(
        con,
        [Candle("SOL", "1h", next_t, next_t + HOUR_MS - 1, 130.0, 131.0, 110.0, 115.0, 100.0, 30)],
    )
    c2 = eng.step(now_ms=next_t + HOUR_MS + 5_000)
    assert c2.exits == 1

    day = datetime.fromtimestamp(now / 1000, UTC).strftime("%Y-%m-%d")
    rep = build_daily_report(con, day, mode="paper")
    assert rep.closed_trades == 1 and rep.pnl_usd < 0
    txt = format_daily_report_id(rep)
    assert "Laporan Harian Sauh" in txt and "95% Wilson" in txt
    con.close()

    # CLI report command
    rc = main(["report", "--day", day, "--db", str(db), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == EXIT_OK and payload["report"]["closed_trades"] == 1

    # CLI run refuses live without both keys (D9)
    monkeypatch.delenv("SAUH_LIVE", raising=False)
    live_cfg = tmp_path / "live.toml"
    live_cfg.write_text('[run]\nmode = "live"\nconfirm_live = true\n', encoding="utf-8")
    rc = main(["run", "--config", str(live_cfg), "--db", str(db), "--once", "--json"])
    assert rc == EXIT_USAGE
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "LIVE_NOT_CONFIRMED"


def test_paper_engine_emits_telegram_alerts_on_entry_and_exit(tmp_path: Path) -> None:
    db = tmp_path / "tg_paper.db"
    con = connect(str(db))
    last_t = _seed_breakout_bars(con, "SOL")
    now = last_t + HOUR_MS + 5_000
    sent: list[str] = []
    notifier = TelegramNotifier(
        env={"TELEGRAM_BOT_TOKEN": "123456789:AaBbCcDdEeFfGgHhIiJjKkLl", "TELEGRAM_CHAT_ID": "42"},
        transport=lambda _u, p: sent.append(str(p["text"])),
    )
    cfg = Config(mode="paper", coins=("SOL",), interval="1h", equity0=200.0)
    eng = PaperEngine(
        con, cfg, strategy="donchian", mid_provider=lambda c: 130.0, notifier=notifier
    )
    eng.step(now_ms=now)

    next_t = last_t + HOUR_MS
    upsert_candles(
        con,
        [Candle("SOL", "1h", next_t, next_t + HOUR_MS - 1, 130.0, 131.0, 110.0, 115.0, 100.0, 30)],
    )
    eng.step(now_ms=next_t + HOUR_MS + 5_000)
    con.close()

    assert len(sent) == 2
    assert "MASUK LONG SOL" in sent[0]
    assert "KELUAR LONG SOL" in sent[1]
