"""Exchange rules that are pure math: tick/size rounding, margin, liquidation price.

Source for the rounding rules: examples/rounding.py in hyperliquid-python-sdk
(prices: at most 5 significant figures and at most 6 - szDecimals decimals for perps;
integer prices are always allowed; sizes: at most szDecimals decimals).
"""

from __future__ import annotations

import math

PERP_MAX_DECIMALS = 6


def round_price(px: float, sz_decimals: int) -> float:
    """Round a perp price to a value the exchange accepts."""
    if not math.isfinite(px) or px <= 0:
        raise ValueError(f"invalid price {px!r}")
    if px > 100_000:
        return float(round(px))
    return round(float(f"{px:.5g}"), PERP_MAX_DECIMALS - sz_decimals)


def floor_size(sz: float, sz_decimals: int) -> float:
    """Round a size DOWN so that the risk actually taken never exceeds the risk budget."""
    if not math.isfinite(sz) or sz < 0:
        raise ValueError(f"invalid size {sz!r}")
    q = 10**sz_decimals
    return math.floor(sz * q + 1e-9) / q


def maintenance_margin_rate(max_leverage: float) -> float:
    """Maintenance margin is half of the initial margin fraction at max leverage.

    Verify against the current docs and `meta` before relying on it: tiers exist for large sizes.
    """
    if max_leverage <= 0:
        raise ValueError("max_leverage must be positive")
    return 1.0 / (2.0 * max_leverage)


def liquidation_price(entry_px: float, side: int, leverage: float, mmr: float) -> float | None:
    """Isolated-margin liquidation price. side: +1 long, -1 short.

    Long : equity = margin + q (p - p0) hits mmr * q * p  =>  p = p0 (1 - 1/L) / (1 - mmr)
    Short: equity = margin + q (p0 - p) hits mmr * q * p  =>  p = p0 (1 + 1/L) / (1 + mmr)
    Returns None when the position cannot be liquidated from below (long with L <= 1).
    """
    if side not in (1, -1):
        raise ValueError("side must be +1 or -1")
    if leverage <= 0:
        raise ValueError("leverage must be positive")
    if side == 1:
        px = entry_px * (1.0 - 1.0 / leverage) / (1.0 - mmr)
        return px if px > 0 else None
    return entry_px * (1.0 + 1.0 / leverage) / (1.0 + mmr)


def meets_min_notional(size: float, px: float, min_notional: float = 10.0) -> bool:
    """Minimum order value. The 10 USD default is unverified: confirm on the exchange."""
    return size * px >= min_notional
