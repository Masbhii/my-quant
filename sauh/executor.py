"""Testnet and tiny-live execution adapter.

This is the ONLY module in Sauh allowed to import `hyperliquid` (`hyperliquid-python-sdk==0.24.1`)
and the only module allowed to submit orders. Live execution is gated behind the D9 two-key switch.
All exchange calls go through `ExchangeGateway` so fault-injection drills run offline against fakes.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from .config import Config, live_allowed
from .hl_info import MAINNET_URL, TESTNET_URL
from .journal import (
    init_journal,
    load_open_positions,
    record_event,
    record_fill,
    record_order,
    record_position,
)
from .orders import OrderPlan, entry_order, protective_orders, reconcile
from .rules import floor_size, round_price


class LiveGateError(PermissionError):
    """Raised whenever live execution is requested without satisfying D9."""


def make_cloid(mode: str, coin: str, bar_t: int, leg: str) -> str:
    """Deterministic 16-byte hex cloid ('0x' + 32 hex chars) per SDK 0.24.1 `Cloid`."""
    digest = hashlib.blake2b(f"{mode}:{coin}:{bar_t}:{leg}".encode(), digest_size=16).hexdigest()
    return f"0x{digest}"


class ExchangeGateway(Protocol):
    def bulk_orders(self, orders: list[dict[str, Any]]) -> dict[str, Any]: ...

    def schedule_cancel(self, time_ms: int | None) -> Any: ...

    def user_state(self) -> dict[str, Any]: ...

    def open_orders(self) -> list[dict[str, Any]]: ...

    def user_fills(self) -> list[dict[str, Any]]: ...

    def query_order_by_cloid(self, cloid: str) -> dict[str, Any] | None: ...

    def bulk_cancel(self, cancels: list[dict[str, Any]]) -> Any: ...

    def all_mids(self) -> dict[str, float]: ...


class HyperliquidSDKGateway:
    """Thin wrapper over `hyperliquid-python-sdk==0.24.1` (`Exchange`, `Info`, `Cloid`).

    Private key is passed straight to `eth_account.Account.from_key` and never stored on `self`
    or logged. Info queries always use `account_address` (main account), never the API wallet
    address (per Hyperliquid docs, F6).
    """

    def __init__(
        self,
        *,
        api_private_key: str,
        account_address: str,
        testnet: bool = True,
        timeout: float = 15.0,
    ) -> None:
        from eth_account import Account
        from hyperliquid.exchange import Exchange
        from hyperliquid.info import Info
        from hyperliquid.utils.types import Cloid

        base_url = TESTNET_URL if testnet else MAINNET_URL
        wallet = Account.from_key(api_private_key)
        self._account_address = account_address
        self._cloid_cls = Cloid
        self._info = Info(base_url=base_url, skip_ws=True, timeout=timeout)
        self._exchange = Exchange(
            wallet=wallet,
            base_url=base_url,
            account_address=account_address,
            timeout=timeout,
        )

    def _to_sdk_order(self, order: dict[str, Any]) -> dict[str, Any]:
        req = dict(order)
        if "cloid" in req and isinstance(req["cloid"], str):
            req["cloid"] = self._cloid_cls.from_str(req["cloid"])
        return req

    def bulk_orders(self, orders: list[dict[str, Any]]) -> dict[str, Any]:
        sdk_reqs: Any = [self._to_sdk_order(o) for o in orders]
        res: dict[str, Any] = self._exchange.bulk_orders(sdk_reqs, grouping="na")
        return res

    def schedule_cancel(self, time_ms: int | None) -> Any:
        return self._exchange.schedule_cancel(time_ms)

    def user_state(self) -> dict[str, Any]:
        res: dict[str, Any] = self._info.user_state(self._account_address)
        return res

    def open_orders(self) -> list[dict[str, Any]]:
        res: list[dict[str, Any]] = self._info.frontend_open_orders(self._account_address)
        return res

    def user_fills(self) -> list[dict[str, Any]]:
        res: list[dict[str, Any]] = self._info.user_fills(self._account_address)
        return res

    def query_order_by_cloid(self, cloid: str) -> dict[str, Any] | None:
        res: dict[str, Any] | None = self._info.query_order_by_cloid(
            self._account_address, self._cloid_cls.from_str(cloid)
        )
        return res

    def bulk_cancel(self, cancels: list[dict[str, Any]]) -> Any:
        sdk_cancels: Any = cancels
        return self._exchange.bulk_cancel(sdk_cancels)

    def all_mids(self) -> dict[str, float]:
        raw = self._info.all_mids()
        return {str(k): float(v) for k, v in raw.items()}


def parse_exchange_positions(user_state: dict[str, Any]) -> dict[str, float]:
    """Extract {coin: signed_size} from Hyperliquid `user_state` payload."""
    out: dict[str, float] = {}
    for entry in user_state.get("assetPositions", []):
        pos = entry.get("position", entry)
        coin = str(pos["coin"])
        szi = float(pos["szi"])
        if abs(szi) > 1e-12:
            out[coin] = szi
    return out


@dataclass(frozen=True)
class ExecutionOutcome:
    ok: bool
    status: str
    filled_size: float = 0.0
    avg_px: float = 0.0
    stop_verified: bool = False
    detail: str = ""


class Executor:
    """Order lifecycle manager: reconcile, dead-man switch, IOC entry, verified stop, flatten."""

    def __init__(
        self,
        con: sqlite3.Connection,
        cfg: Config,
        gateway: ExchangeGateway,
        *,
        env: Mapping[str, str] | None = None,
        clock_ms: Any = lambda: int(time.time() * 1000),
    ) -> None:
        if cfg.mode not in ("testnet", "live"):
            raise ValueError(f"Executor requires mode 'testnet' or 'live', got {cfg.mode!r}")
        if cfg.mode == "live" and not live_allowed(cfg, env or {}):
            raise LiveGateError(
                "LIVE_NOT_CONFIRMED: live execution requires mode='live', "
                "confirm_live=true and SAUH_LIVE=1 (D9)"
            )
        init_journal(con)
        self.con = con
        self.cfg = cfg
        self.mode = cfg.mode
        self.gateway = gateway
        self._clock = clock_ms

    def _cloid_seen(self, cloid: str) -> bool:
        row = self.con.execute(
            "SELECT 1 FROM orders WHERE mode=? AND cloid=? LIMIT 1", (self.mode, cloid)
        ).fetchone()
        return row is not None

    def refresh_deadman(self, now_ms: int | None = None, ahead_ms: int = 300_000) -> None:
        """D12: push `schedule_cancel` forward every cycle so resting orders cancel on crash."""
        ts = self._clock() if now_ms is None else now_ms
        self.gateway.schedule_cancel(ts + ahead_ms)

    def reconcile_startup(self, now_ms: int | None = None) -> list[dict[str, Any]]:
        """D13: reconcile local journal against exchange before any trading.

        - `local_only`: position closed on exchange while bot was down -> record close from fills.
        - `exchange_only` / `side_flip` / `size_mismatch`: NEVER touch silently; log & return.
        """
        ts = self._clock() if now_ms is None else now_ms
        local_pos = load_open_positions(self.con, self.mode)
        local_map = {c: p.side * p.size for c, p in local_pos.items()}
        exch_map = parse_exchange_positions(self.gateway.user_state())
        diffs = reconcile(local_map, exch_map)
        if not diffs:
            record_event(self.con, ts_ms=ts, mode=self.mode, kind="RECONCILE_OK", detail="clean")
            return []

        fills = self.gateway.user_fills()
        unresolved: list[dict[str, Any]] = []
        for d in diffs:
            coin = str(d["coin"])
            kind = str(d["kind"])
            if kind == "local_only":
                pos = local_pos[coin]
                coin_fills = [f for f in fills if f.get("coin") == coin]
                last_fill = coin_fills[-1] if coin_fills else {}
                reason = str(last_fill.get("dir", "exchange_closed"))
                if last_fill.get("liquidation"):
                    reason = "liquidation"
                exit_px = float(last_fill.get("px", pos.entry_px))
                fee = float(last_fill.get("fee", 0.0))
                closed_pnl = (
                    float(last_fill["closedPnl"])
                    if "closedPnl" in last_fill
                    else pos.side * pos.size * (exit_px - pos.entry_px) - fee
                )
                r_mult = closed_pnl / pos.risk_usd if pos.risk_usd > 0 else 0.0
                record_fill(
                    self.con,
                    ts_ms=ts,
                    mode=self.mode,
                    coin=coin,
                    side=-pos.side,
                    size=pos.size,
                    fill_px=exit_px,
                    fee_usd=fee,
                    pnl_usd=closed_pnl,
                    r_mult=r_mult,
                    reason=f"reconcile:{reason}",
                    bar_t=pos.entry_bar_t,
                )
                record_position(
                    self.con,
                    ts_ms=ts,
                    mode=self.mode,
                    coin=coin,
                    side=pos.side,
                    size=0.0,
                    entry_px=pos.entry_px,
                    stop_px=pos.stop_px,
                    risk_usd=pos.risk_usd,
                    entry_bar_t=pos.entry_bar_t,
                    status="CLOSED",
                )
                record_event(
                    self.con,
                    ts_ms=ts,
                    mode=self.mode,
                    kind="RECONCILE_LOCAL_CLOSED",
                    coin=coin,
                    detail=f"closed on exchange ({reason}) px={exit_px}",
                )
            else:
                record_event(
                    self.con,
                    ts_ms=ts,
                    mode=self.mode,
                    kind="RECONCILE_MISMATCH",
                    coin=coin,
                    detail=f"{kind}: local={d['local']} exchange={d['exchange']}",
                )
                unresolved.append(d)
        return unresolved

    def _extract_fill(self, resp: dict[str, Any], cloid: str) -> tuple[float, float, str | None]:
        """Parse (filled_size, avg_px, error_msg) from bulk_orders response."""
        statuses = resp.get("response", {}).get("data", {}).get("statuses", [])
        if statuses:
            st = statuses[0]
            if isinstance(st, dict) and "error" in st:
                return 0.0, 0.0, str(st["error"])
            if isinstance(st, dict) and "filled" in st:
                f = st["filled"]
                return float(f["totalSz"]), float(f["avgPx"]), None
        # Fallback: check user_fills by cloid
        for f in self.gateway.user_fills():
            if f.get("cloid") == cloid:
                return float(f["sz"]), float(f["px"]), None
        return 0.0, 0.0, None

    def _flatten_coin(
        self, coin: str, signed_size: float, sz_decimals: int, now_ms: int, reason: str
    ) -> None:
        is_buy = signed_size < 0
        sz = floor_size(abs(signed_size), sz_decimals)
        if sz <= 0:
            return
        mids = self.gateway.all_mids()
        ref = mids.get(coin, 0.0)
        limit_px = round_price(ref * (1.05 if is_buy else 0.95), sz_decimals) if ref > 0 else 0.0
        cloid = make_cloid(self.mode, coin, now_ms, f"flatten:{reason}")
        req = {
            "coin": coin,
            "is_buy": is_buy,
            "sz": sz,
            "limit_px": limit_px,
            "order_type": {"limit": {"tif": "Ioc"}},
            "reduce_only": True,
            "cloid": cloid,
        }
        self.gateway.bulk_orders([req])
        record_order(
            self.con,
            ts_ms=now_ms,
            mode=self.mode,
            coin=coin,
            side=1 if is_buy else -1,
            size=sz,
            limit_px=limit_px,
            order_type="flatten_ioc",
            reduce_only=True,
            status="SUBMITTED",
            cloid=cloid,
        )

    def execute_entry(
        self,
        plan: OrderPlan,
        *,
        risk_usd: float,
        bar_t: int,
        now_ms: int | None = None,
    ) -> ExecutionOutcome:
        """D11/D12 safe entry: cloid dedup -> IOC entry -> verified stop (or immediate flatten)."""
        ts = self._clock() if now_ms is None else now_ms
        entry_cloid = make_cloid(self.mode, plan.coin, bar_t, "entry")
        if self._cloid_seen(entry_cloid):
            record_event(
                self.con,
                ts_ms=ts,
                mode=self.mode,
                kind="DUPLICATE_CLOID",
                coin=plan.coin,
                detail=f"blocked duplicate entry cloid {entry_cloid}",
            )
            return ExecutionOutcome(False, "DUPLICATE_CLOID", detail=entry_cloid)

        req = entry_order(plan)
        req["cloid"] = entry_cloid
        side = 1 if plan.is_buy else -1

        try:
            resp = self.gateway.bulk_orders([req])
        except TimeoutError:
            # Appendix E: query by cloid before retrying on timeout!
            queried = self.gateway.query_order_by_cloid(entry_cloid)
            record_event(
                self.con,
                ts_ms=ts,
                mode=self.mode,
                kind="TIMEOUT_QUERIED_CLOID",
                coin=plan.coin,
                detail=f"cloid={entry_cloid} found={queried is not None}",
            )
            if queried is None:
                return ExecutionOutcome(False, "API_TIMEOUT_UNFILLED", detail=entry_cloid)
            resp = {"response": {"data": {"statuses": [queried]}}}

        filled_sz, avg_px, err = self._extract_fill(resp, entry_cloid)
        record_order(
            self.con,
            ts_ms=ts,
            mode=self.mode,
            coin=plan.coin,
            side=side,
            size=plan.size,
            limit_px=plan.entry_limit_px,
            order_type="entry_ioc",
            reduce_only=False,
            status="REJECTED" if err else ("FILLED" if filled_sz > 0 else "UNFILLED"),
            cloid=entry_cloid,
            bar_t=bar_t,
        )
        if err:
            record_event(
                self.con,
                ts_ms=ts,
                mode=self.mode,
                kind="ORDER_REJECTED",
                coin=plan.coin,
                detail=err,
            )
            return ExecutionOutcome(False, "ORDER_REJECTED", detail=err)
        if filled_sz <= 0:
            return ExecutionOutcome(False, "UNFILLED")

        # Journal the actual fill and OPEN position immediately (even if a crash follows).
        record_fill(
            self.con,
            ts_ms=ts,
            mode=self.mode,
            coin=plan.coin,
            side=side,
            size=filled_sz,
            fill_px=avg_px,
            fee_usd=0.0,
            reason="entry",
            cloid=entry_cloid,
            bar_t=bar_t,
        )
        record_position(
            self.con,
            ts_ms=ts,
            mode=self.mode,
            coin=plan.coin,
            side=side,
            size=filled_sz,
            entry_px=avg_px,
            stop_px=plan.stop_trigger_px,
            risk_usd=risk_usd,
            entry_bar_t=bar_t,
            status="OPEN",
        )

        # Place protective reduce-only stop sized to the ACTUAL filled amount.
        prot = protective_orders(plan, filled_sz)
        sl_cloid = make_cloid(self.mode, plan.coin, bar_t, "sl")
        for idx, o in enumerate(prot):
            o["cloid"] = sl_cloid if idx == 0 else make_cloid(self.mode, plan.coin, bar_t, "tp")

        stop_ok = False
        stop_err = ""
        try:
            prot_resp = self.gateway.bulk_orders(prot)
            statuses = prot_resp.get("response", {}).get("data", {}).get("statuses", [])
            if statuses and isinstance(statuses[0], dict) and "error" in statuses[0]:
                stop_err = str(statuses[0]["error"])
            else:
                # Verify the stop is actually resting in open orders!
                open_ords = self.gateway.open_orders()
                stop_ok = any(
                    o.get("coin") == plan.coin
                    and (o.get("cloid") == sl_cloid or o.get("reduceOnly") is True)
                    for o in open_ords
                )
                if not stop_ok:
                    stop_err = "stop not found in open_orders"
        except Exception as exc:
            stop_err = str(exc)

        if not stop_ok:
            record_event(
                self.con,
                ts_ms=ts,
                mode=self.mode,
                kind="STOP_PLACEMENT_FAILED",
                coin=plan.coin,
                detail=f"{stop_err}; flattening immediately",
            )
            self._flatten_coin(plan.coin, side * filled_sz, plan.sz_decimals, ts, "stop_failed")
            record_position(
                self.con,
                ts_ms=ts,
                mode=self.mode,
                coin=plan.coin,
                side=side,
                size=0.0,
                entry_px=avg_px,
                stop_px=plan.stop_trigger_px,
                risk_usd=risk_usd,
                entry_bar_t=bar_t,
                status="CLOSED",
            )
            return ExecutionOutcome(
                False,
                "STOP_PLACEMENT_FAILED",
                filled_size=filled_sz,
                avg_px=avg_px,
                stop_verified=False,
                detail=stop_err,
            )

        record_order(
            self.con,
            ts_ms=ts,
            mode=self.mode,
            coin=plan.coin,
            side=-side,
            size=filled_sz,
            limit_px=plan.stop_limit_px,
            order_type="stop_sl",
            reduce_only=True,
            status="RESTING",
            cloid=sl_cloid,
            bar_t=bar_t,
        )
        return ExecutionOutcome(
            True, "OK", filled_size=filled_sz, avg_px=avg_px, stop_verified=True
        )

    def flatten_all(
        self, sz_decimals_map: Mapping[str, int], now_ms: int | None = None
    ) -> dict[str, Any]:
        """Cancel all resting orders and close every open position reduce-only IOC."""
        ts = self._clock() if now_ms is None else now_ms
        open_ords = self.gateway.open_orders()
        cancels = [{"coin": o["coin"], "oid": o["oid"]} for o in open_ords if "oid" in o]
        if cancels:
            self.gateway.bulk_cancel(cancels)
        exch_pos = parse_exchange_positions(self.gateway.user_state())
        for coin, szi in exch_pos.items():
            sz_dec = sz_decimals_map.get(coin, 2)
            self._flatten_coin(coin, szi, sz_dec, ts, "operator_flatten")
        record_event(
            self.con,
            ts_ms=ts,
            mode=self.mode,
            kind="FLATTEN_ALL",
            detail=f"cancelled={len(cancels)} flattened={sorted(exch_pos)}",
        )
        return {"cancelled": len(cancels), "flattened": exch_pos}
