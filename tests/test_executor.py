"""Phase 6 tests and fault-injection drills for executor.py.

Uses an in-memory FakeGateway implementing ExchangeGateway so every live failure mode
(partial fill, stop failure + flatten, crash between fill and stop, duplicate cloid,
timeout query-by-cloid, reconcile local_only/exchange_only, D9 gate) is tested deterministically.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sauh.cli import EXIT_USAGE, main
from sauh.config import Config
from sauh.executor import Executor, LiveGateError, make_cloid
from sauh.journal import load_open_positions, record_position
from sauh.orders import plan_entry
from sauh.store import connect


class FakeGateway:
    def __init__(self) -> None:
        self.sent_batches: list[list[dict[str, Any]]] = []
        self.seen_cloids: set[str] = set()
        self.resting: list[dict[str, Any]] = []
        self.positions: dict[str, float] = {}
        self.fills: list[dict[str, Any]] = []
        self.mids: dict[str, float] = {"SOL": 100.0, "BTC": 50000.0}
        self.cancelled: list[dict[str, Any]] = []
        self.deadman_ts: int | None = None
        # Fault injection knobs
        self.next_fill_sz: float | None = None
        self.next_fill_px: float = 100.0
        self.reject_entry_reason: str | None = None
        self.fail_stop_reason: str | None = None
        self.drop_stop_from_open_orders: bool = False
        self.timeout_once_with_cloid_fill: bool = False
        self._oid = 1

    def bulk_orders(self, orders: list[dict[str, Any]]) -> dict[str, Any]:
        self.sent_batches.append(orders)
        first = orders[0]
        cloid = first.get("cloid")
        if cloid and cloid in self.seen_cloids:
            return {"response": {"data": {"statuses": [{"error": "Duplicate cloid"}]}}}

        if not first.get("reduce_only"):
            if self.timeout_once_with_cloid_fill:
                self.timeout_once_with_cloid_fill = False
                if cloid:
                    self.seen_cloids.add(cloid)
                self.positions[first["coin"]] = (
                    float(first["sz"]) if first["is_buy"] else -float(first["sz"])
                )
                raise TimeoutError("simulated network timeout after submit")
            if cloid:
                self.seen_cloids.add(cloid)
            if self.reject_entry_reason:
                return {"response": {"data": {"statuses": [{"error": self.reject_entry_reason}]}}}
            sz = self.next_fill_sz if self.next_fill_sz is not None else float(first["sz"])
            self.positions[first["coin"]] = sz if first["is_buy"] else -sz
            return {
                "response": {
                    "data": {
                        "statuses": [
                            {"filled": {"totalSz": str(sz), "avgPx": str(self.next_fill_px)}}
                        ]
                    }
                }
            }

        # Protective stop or flatten order
        if "trigger" in first.get("order_type", {}):
            if self.fail_stop_reason:
                return {"response": {"data": {"statuses": [{"error": self.fail_stop_reason}]}}}
            if not self.drop_stop_from_open_orders:
                self.resting.append(
                    {
                        "coin": first["coin"],
                        "oid": self._oid,
                        "cloid": cloid,
                        "reduceOnly": True,
                        "sz": first["sz"],
                    }
                )
                self._oid += 1
            return {"response": {"data": {"statuses": [{"resting": {"oid": self._oid}}]}}}

        # Flatten IOC
        self.positions.pop(first["coin"], None)
        return {
            "response": {
                "data": {"statuses": [{"filled": {"totalSz": str(first["sz"]), "avgPx": "99.5"}}]}
            }
        }

    def schedule_cancel(self, time_ms: int | None) -> Any:
        self.deadman_ts = time_ms
        return {"status": "ok"}

    def user_state(self) -> dict[str, Any]:
        return {
            "assetPositions": [
                {"position": {"coin": c, "szi": str(sz)}} for c, sz in self.positions.items()
            ]
        }

    def open_orders(self) -> list[dict[str, Any]]:
        return list(self.resting)

    def user_fills(self) -> list[dict[str, Any]]:
        return list(self.fills)

    def query_order_by_cloid(self, cloid: str) -> dict[str, Any] | None:
        if cloid in self.seen_cloids:
            return {"filled": {"totalSz": "2.0", "avgPx": str(self.next_fill_px)}}
        return None

    def bulk_cancel(self, cancels: list[dict[str, Any]]) -> Any:
        self.cancelled.extend(cancels)
        oids = {c["oid"] for c in cancels}
        self.resting = [r for r in self.resting if r.get("oid") not in oids]
        return {"status": "ok"}

    def all_mids(self) -> dict[str, float]:
        return dict(self.mids)


def test_only_executor_imports_hyperliquid_sdk() -> None:
    sauh_dir = Path(__file__).resolve().parent.parent / "sauh"
    importers = [
        p.name
        for p in sorted(sauh_dir.glob("*.py"))
        if "from hyperliquid" in p.read_text(encoding="utf-8")
        or "import hyperliquid" in p.read_text(encoding="utf-8")
    ]
    assert importers == ["executor.py"]


def test_cloid_format_is_valid_sdk_16_bytes() -> None:
    c = make_cloid("testnet", "SOL", 1_700_000_000_000, "entry")
    assert c.startswith("0x") and len(c) == 34
    int(c[2:], 16)
    try:
        from hyperliquid.utils.types import Cloid

        assert Cloid.from_str(c).to_raw() == c
    except ImportError:
        pass


def test_live_gate_d9_refuses_without_both_keys(tmp_path: Path) -> None:
    con = connect(str(tmp_path / "gate.db"))
    gw = FakeGateway()
    cfg_no_flag = Config(mode="live", confirm_live=False)
    cfg_flag = Config(mode="live", confirm_live=True)

    with pytest.raises(LiveGateError):
        Executor(con, cfg_no_flag, gw, env={"SAUH_LIVE": "1"})
    with pytest.raises(LiveGateError):
        Executor(con, cfg_flag, gw, env={})
    with pytest.raises(LiveGateError):
        Executor(con, cfg_flag, gw, env={"SAUH_LIVE": "0"})

    # Only succeeds when BOTH keys are satisfied
    exe = Executor(con, cfg_flag, gw, env={"SAUH_LIVE": "1"})
    assert exe.mode == "live"
    con.close()


def test_partial_fill_sizes_stop_to_filled_amount_and_verifies_resting(tmp_path: Path) -> None:
    con = connect(str(tmp_path / "partial.db"))
    gw = FakeGateway()
    gw.next_fill_sz = 3.25  # requested 5.0, exchange partially filled 3.25
    gw.next_fill_px = 100.05
    exe = Executor(con, Config(mode="testnet", coins=("SOL",)), gw)
    plan = plan_entry("SOL", "long", 5.0, 100.0, 98.0, sz_decimals=2)

    out = exe.execute_entry(plan, risk_usd=10.0, bar_t=1_700_000_000_000, now_ms=1_700_000_005_000)
    assert out.ok and out.filled_size == 3.25 and out.stop_verified is True
    # Stop order was sized to 3.25 (not 5.0)
    stop_batch = gw.sent_batches[1]
    assert stop_batch[0]["sz"] == 3.25 and stop_batch[0]["reduce_only"] is True
    assert load_open_positions(con, "testnet")["SOL"].size == 3.25
    con.close()


def test_stop_placement_failure_flattens_immediately(tmp_path: Path) -> None:
    con = connect(str(tmp_path / "stopfail.db"))
    gw = FakeGateway()
    gw.fail_stop_reason = "Reduce only order would increase position"
    exe = Executor(con, Config(mode="testnet", coins=("SOL",)), gw)
    plan = plan_entry("SOL", "long", 2.0, 100.0, 98.0, sz_decimals=2)

    out = exe.execute_entry(plan, risk_usd=4.0, bar_t=1_700_000_000_000, now_ms=1_700_000_005_000)
    assert not out.ok and out.status == "STOP_PLACEMENT_FAILED"
    assert gw.positions == {}  # flattened immediately
    assert load_open_positions(con, "testnet") == {}
    kinds = {r[0] for r in con.execute("SELECT kind FROM events").fetchall()}
    assert "STOP_PLACEMENT_FAILED" in kinds
    con.close()


def test_drill_crash_between_entry_fill_and_stop_reconciles_d13(tmp_path: Path) -> None:
    """Drill: process crashes right after exchange fills entry (before stop/journal),
    then restarts -> reconcile_startup detects exchange_only and NEVER auto-closes or adopts."""
    con = connect(str(tmp_path / "crash.db"))
    gw = FakeGateway()
    gw.positions["SOL"] = 2.0  # exchange filled, but bot died before journaling or placing stop
    exe = Executor(con, Config(mode="testnet", coins=("SOL",)), gw)

    unresolved = exe.reconcile_startup(now_ms=1_700_000_010_000)
    assert len(unresolved) == 1 and unresolved[0]["kind"] == "exchange_only"
    assert gw.positions["SOL"] == 2.0  # NOT silently closed
    assert load_open_positions(con, "testnet") == {}  # NOT silently adopted
    assert gw.sent_batches == []
    kinds = {r[0] for r in con.execute("SELECT kind FROM events").fetchall()}
    assert "RECONCILE_MISMATCH" in kinds
    con.close()


def test_drill_duplicate_cloid_is_deduplicated(tmp_path: Path) -> None:
    con = connect(str(tmp_path / "cloid.db"))
    gw = FakeGateway()
    exe = Executor(con, Config(mode="testnet", coins=("SOL",)), gw)
    plan = plan_entry("SOL", "long", 2.0, 100.0, 98.0, sz_decimals=2)

    o1 = exe.execute_entry(plan, risk_usd=4.0, bar_t=1_700_000_000_000, now_ms=1_700_000_005_000)
    batches_after_1 = len(gw.sent_batches)
    o2 = exe.execute_entry(plan, risk_usd=4.0, bar_t=1_700_000_000_000, now_ms=1_700_000_006_000)
    assert o1.ok and not o2.ok and o2.status == "DUPLICATE_CLOID"
    assert len(gw.sent_batches) == batches_after_1  # second call never sent to exchange
    con.close()


def test_reconcile_local_only_records_exchange_stop_close(tmp_path: Path) -> None:
    con = connect(str(tmp_path / "local_only.db"))
    gw = FakeGateway()
    exe = Executor(con, Config(mode="testnet", coins=("SOL",)), gw)
    record_position(
        con,
        ts_ms=1_700_000_000_000,
        mode="testnet",
        coin="SOL",
        side=1,
        size=2.0,
        entry_px=100.0,
        stop_px=98.0,
        risk_usd=4.0,
        entry_bar_t=1_700_000_000_000,
        status="OPEN",
    )
    gw.fills.append(
        {
            "coin": "SOL",
            "px": "98.0",
            "sz": "2.0",
            "fee": "0.09",
            "closedPnl": "-4.09",
            "dir": "Close Long",
        }
    )
    unresolved = exe.reconcile_startup(now_ms=1_700_000_050_000)
    assert unresolved == []
    assert load_open_positions(con, "testnet") == {}
    kinds = {r[0] for r in con.execute("SELECT kind FROM events").fetchall()}
    assert "RECONCILE_LOCAL_CLOSED" in kinds
    con.close()


def test_timeout_queries_by_cloid_and_rejected_order_is_logged(tmp_path: Path) -> None:
    con = connect(str(tmp_path / "to.db"))
    gw = FakeGateway()
    gw.timeout_once_with_cloid_fill = True
    exe = Executor(con, Config(mode="testnet", coins=("SOL",)), gw)
    plan = plan_entry("SOL", "long", 2.0, 100.0, 98.0, sz_decimals=2)

    out = exe.execute_entry(plan, risk_usd=4.0, bar_t=1_700_000_000_000, now_ms=1_700_000_005_000)
    assert out.ok and out.filled_size == 2.0 and out.stop_verified is True
    kinds = {r[0] for r in con.execute("SELECT kind FROM events").fetchall()}
    assert "TIMEOUT_QUERIED_CLOID" in kinds

    # Rejected order reason logged
    gw.reject_entry_reason = "Insufficient margin"
    out2 = exe.execute_entry(plan, risk_usd=4.0, bar_t=1_700_003_600_000, now_ms=1_700_003_605_000)
    assert not out2.ok and out2.status == "ORDER_REJECTED" and "Insufficient margin" in out2.detail
    con.close()


def test_deadman_and_flatten_all_and_cli_confirm(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    con = connect(str(tmp_path / "flat.db"))
    gw = FakeGateway()
    exe = Executor(con, Config(mode="testnet", coins=("SOL",)), gw)
    exe.refresh_deadman(now_ms=1_000_000, ahead_ms=300_000)
    assert gw.deadman_ts == 1_300_000

    gw.positions["SOL"] = 2.0
    gw.resting.append({"coin": "SOL", "oid": 99, "reduceOnly": True})
    res = exe.flatten_all({"SOL": 2}, now_ms=1_000_100)
    assert res["cancelled"] == 1 and "SOL" in res["flattened"]
    assert gw.positions == {} and gw.resting == []
    con.close()

    # CLI flatten without --confirm is refused
    rc = main(["flatten", "--json"])
    assert rc == EXIT_USAGE
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "CONFIG_INVALID"
