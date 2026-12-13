"""Pure mapping from a sized signal to SDK order requests, plus position reconciliation.

No network and no SDK import here: the live adapter calls these functions and passes the
result to `Exchange.bulk_orders`. Keys follow the SDK's OrderRequest
(coin, is_buy, sz, limit_px, order_type, reduce_only); trigger orders follow
examples/basic_tpsl.py ({"trigger": {"triggerPx", "isMarket", "tpsl"}}).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .rules import floor_size, round_price


@dataclass(frozen=True, slots=True)
class OrderPlan:
    coin: str
    is_buy: bool
    size: float
    entry_limit_px: float
    stop_trigger_px: float
    stop_limit_px: float
    take_profit_px: float | None
    sz_decimals: int


def plan_entry(
    coin: str,
    side: str,
    size: float,
    ref_px: float,
    stop_px: float,
    sz_decimals: int,
    slippage_bps: float = 10.0,
    stop_worst_pct: float = 5.0,
    take_profit_px: float | None = None,
) -> OrderPlan:
    if side not in ("long", "short"):
        raise ValueError("side must be 'long' or 'short'")
    is_long = side == "long"
    if is_long and stop_px >= ref_px or (not is_long and stop_px <= ref_px):
        raise ValueError("stop must be on the losing side of the entry")
    slip = slippage_bps / 10_000.0
    worst = stop_worst_pct / 100.0
    entry = round_price(ref_px * (1 + slip) if is_long else ref_px * (1 - slip), sz_decimals)
    stop_limit = stop_px * (1 - worst) if is_long else stop_px * (1 + worst)
    return OrderPlan(
        coin=coin,
        is_buy=is_long,
        size=floor_size(size, sz_decimals),
        entry_limit_px=entry,
        stop_trigger_px=round_price(stop_px, sz_decimals),
        stop_limit_px=round_price(stop_limit, sz_decimals),
        take_profit_px=None if take_profit_px is None else round_price(take_profit_px, sz_decimals),
        sz_decimals=sz_decimals,
    )


def entry_order(plan: OrderPlan) -> dict[str, Any]:
    """IOC limit entry: never rests on the book, so a missed fill leaves no stale order."""
    return {
        "coin": plan.coin,
        "is_buy": plan.is_buy,
        "sz": plan.size,
        "limit_px": plan.entry_limit_px,
        "order_type": {"limit": {"tif": "Ioc"}},
        "reduce_only": False,
    }


def protective_orders(plan: OrderPlan, filled_size: float) -> list[dict[str, Any]]:
    """Reduce-only stop (and optional take profit), sized to what was ACTUALLY filled."""
    size = floor_size(filled_size, plan.sz_decimals)
    if size <= 0:
        return []
    orders = [
        {
            "coin": plan.coin,
            "is_buy": not plan.is_buy,
            "sz": size,
            "limit_px": plan.stop_limit_px,
            "order_type": {
                "trigger": {"triggerPx": plan.stop_trigger_px, "isMarket": True, "tpsl": "sl"}
            },
            "reduce_only": True,
        }
    ]
    if plan.take_profit_px is not None:
        orders.append(
            {
                "coin": plan.coin,
                "is_buy": not plan.is_buy,
                "sz": size,
                "limit_px": plan.take_profit_px,
                "order_type": {
                    "trigger": {"triggerPx": plan.take_profit_px, "isMarket": True, "tpsl": "tp"}
                },
                "reduce_only": True,
            }
        )
    return orders


def reconcile(
    local: dict[str, float], exchange: dict[str, float], tol: float = 1e-9
) -> list[dict[str, Any]]:
    """Compare signed position sizes (+long, -short) and describe every disagreement."""
    actions: list[dict[str, Any]] = []
    for coin in sorted(set(local) | set(exchange)):
        mine = local.get(coin, 0.0)
        theirs = exchange.get(coin, 0.0)
        if abs(mine - theirs) <= tol:
            continue
        if abs(theirs) <= tol:
            kind = "local_only"  # closed on the exchange: stopped out, liquidated or manual
        elif abs(mine) <= tol:
            kind = "exchange_only"  # a position the bot did not open: never touch silently
        elif mine * theirs < 0:
            kind = "side_flip"
        else:
            kind = "size_mismatch"
        actions.append({"coin": coin, "kind": kind, "local": mine, "exchange": theirs})
    return actions
