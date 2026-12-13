"""Position sizing and portfolio-level risk guards (pure, deterministic, no I/O)."""

from __future__ import annotations

from dataclasses import dataclass

from .rules import floor_size

DAY_MS = 86_400_000


@dataclass(frozen=True, slots=True)
class SizeResult:
    ok: bool
    reason: str
    size: float = 0.0
    notional: float = 0.0
    leverage: float = 0.0
    risk_usd: float = 0.0


def position_size(
    equity: float,
    risk_pct: float,
    entry_px: float,
    stop_px: float,
    max_leverage: float,
    sz_decimals: int,
    min_notional: float = 10.0,
) -> SizeResult:
    """Size a position so that hitting the stop loses at most `risk_pct` of equity."""
    if equity <= 0:
        return SizeResult(False, "no_equity")
    stop_dist = abs(entry_px - stop_px)
    if entry_px <= 0 or stop_px <= 0 or stop_dist <= 0:
        return SizeResult(False, "bad_stop")
    risk_budget = equity * risk_pct / 100.0
    raw = risk_budget / stop_dist
    raw = min(raw, equity * max_leverage / entry_px)  # leverage cap
    size = floor_size(raw, sz_decimals)
    if size <= 0:
        return SizeResult(False, "size_zero")
    notional = size * entry_px
    if notional < min_notional:
        return SizeResult(False, "below_min_notional")
    return SizeResult(True, "ok", size, notional, notional / equity, size * stop_dist)


@dataclass(frozen=True, slots=True)
class RiskLimits:
    max_open_positions: int = 2
    daily_loss_pct: float = 3.0
    max_drawdown_pct: float = 15.0


class RiskGuard:
    """Blocks new entries after a daily loss, too many positions, or a drawdown kill switch.

    `on_equity` must be called every cycle with the account equity so the daily baseline is
    taken at the first observation of each UTC day. The kill switch is sticky: only a human
    restarting the process with a fresh guard clears it.
    """

    def __init__(self, limits: RiskLimits, start_equity: float) -> None:
        self.limits = limits
        self.peak = start_equity
        self.day: int | None = None
        self.day_start_equity = start_equity
        self.killed = False

    def on_equity(self, now_ms: int, equity: float) -> None:
        day = now_ms // DAY_MS
        if day != self.day:
            self.day = day
            self.day_start_equity = equity
        self.peak = max(self.peak, equity)
        if (
            self.peak > 0
            and (self.peak - equity) / self.peak * 100.0 >= self.limits.max_drawdown_pct
        ):
            self.killed = True

    def allow_entry(self, now_ms: int, equity: float, open_positions: int) -> tuple[bool, str]:
        self.on_equity(now_ms, equity)
        if self.killed:
            return False, "kill_switch"
        if open_positions >= self.limits.max_open_positions:
            return False, "max_positions"
        lost = (self.day_start_equity - equity) / self.day_start_equity * 100.0
        if lost >= self.limits.daily_loss_pct:
            return False, "daily_loss_limit"
        return True, "ok"
