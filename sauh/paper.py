"""Paper-trading loop using the same signal, sizing and risk code as backtesting.

Wakes after each bar close, updates SQLite, refuses to trade on stale or gapped data (D14),
simulates fills at the bar-open mid plus adverse slippage, and journals every state transition
append-only so restarts never duplicate entries and the drawdown kill switch stays sticky.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .backtest import bars_from_db
from .collector import backfill_funding, update
from .config import Config
from .hl_info import INTERVAL_MS, InfoClient, ParseError
from .journal import (
    OpenPosition,
    bar_processed,
    init_journal,
    load_latest_equity,
    load_open_positions,
    mark_bar_processed,
    record_equity,
    record_event,
    record_fill,
    record_order,
    record_position,
)
from .notify import (
    TelegramNotifier,
    fmt_entry,
    fmt_exit,
    fmt_kill_switch,
    fmt_stale_data,
)
from .rules import liquidation_price, maintenance_margin_rate
from .sizing import DAY_MS, RiskGuard, RiskLimits, position_size
from .store import find_gaps
from .strategies import Bars
from .walkforward import make_strategy_fn

# Verified live mainnet meta (2026-12-13, F11): (sz_decimals, exchange_max_leverage).
COIN_META: dict[str, tuple[int, int]] = {
    "BTC": (5, 40),
    "ETH": (4, 25),
    "SOL": (2, 20),
    "HYPE": (2, 10),
}


def check_data_freshness(
    bars: Bars, interval: str, now_ms: int, lookback: int = 250
) -> tuple[bool, str, str]:
    """D14: refuse to trade if latest closed bar is older than 2 intervals or lookback has gaps."""
    step = INTERVAL_MS[interval]
    if len(bars) == 0:
        return False, "DATA_STALE", "no candles stored"
    last_close = int(bars.t[-1]) + step
    age_ms = now_ms - last_close
    if age_ms > 2 * step:
        return (
            False,
            "DATA_STALE",
            f"latest closed bar age {age_ms // 1000}s exceeds 2x interval ({2 * step // 1000}s)",
        )
    window_t = [int(x) for x in bars.t[-lookback:]]
    gaps = find_gaps(window_t, step)
    if gaps:
        return False, "DATA_GAP", f"{len(gaps)} gap(s) inside last {len(window_t)} bars"
    return True, "OK", ""


@dataclass(frozen=True)
class CycleSummary:
    ts_ms: int
    equity: float
    cash: float
    open_positions: int
    entries: int
    exits: int
    killed: bool
    skipped_coins: tuple[str, ...]


class PaperEngine:
    """Stateful, restart-safe paper trading runner backed by SQLite."""

    def __init__(
        self,
        con: sqlite3.Connection,
        cfg: Config,
        client: InfoClient | None = None,
        *,
        strategy: str = "donchian",
        params: dict[str, Any] | None = None,
        slippage_bps: float = 2.0,
        taker_fee: float = 0.00045,
        min_notional: float = 10.0,
        mid_provider: Callable[[str], float | None] | None = None,
        notifier: TelegramNotifier | None = None,
        clock_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        init_journal(con)
        self.con = con
        self.cfg = cfg
        self.mode = "paper"
        self.client = client
        self.strategy = strategy
        self.params = dict(params) if params else {}
        self._make_sig = make_strategy_fn(strategy)
        self.slip = slippage_bps / 10_000.0
        self.taker_fee = taker_fee
        self.min_notional = min_notional
        self._mid = mid_provider
        self._notify = notifier if notifier is not None else TelegramNotifier()
        self._clock = clock_ms
        self._sleep = sleep_fn

        # Reconstruct state from append-only journal (restart safety + sticky kill switch).
        self.positions: dict[str, OpenPosition] = load_open_positions(con, self.mode)
        limits = RiskLimits(
            max_open_positions=cfg.max_open_positions,
            daily_loss_pct=cfg.daily_loss_pct,
            max_drawdown_pct=cfg.max_drawdown_pct,
        )
        prev = load_latest_equity(con, self.mode)
        if prev is not None:
            self.cash = prev.cash
            self.guard = RiskGuard(limits, start_equity=prev.peak)
            self.guard.peak = prev.peak
            self.guard.day = prev.ts_ms // DAY_MS
            self.guard.day_start_equity = prev.day_start_equity
            self.guard.killed = prev.killed
        else:
            self.cash = cfg.equity0
            self.guard = RiskGuard(limits, start_equity=cfg.equity0)

    def _ref_price(self, coin: str, fallback: float) -> float:
        if self._mid is not None:
            try:
                px = self._mid(coin)
                if px is not None and px > 0:
                    return float(px)
            except Exception:
                pass
        return fallback

    def _unrealized(self, marks: dict[str, float]) -> float:
        total = 0.0
        for coin, pos in self.positions.items():
            px = marks.get(coin, pos.entry_px)
            total += pos.side * pos.size * (px - pos.entry_px)
        return total

    def _close_position(
        self,
        ts_ms: int,
        pos: OpenPosition,
        exit_px: float,
        reason: str,
        bar_t: int,
    ) -> None:
        gross = pos.side * pos.size * (exit_px - pos.entry_px)
        exit_fee = self.taker_fee * pos.size * exit_px
        self.cash += gross - exit_fee
        total_fees = pos.entry_fee + exit_fee
        pnl = gross - total_fees - pos.funding_paid
        r_mult = pnl / pos.risk_usd if pos.risk_usd > 0 else 0.0

        record_order(
            self.con,
            ts_ms=ts_ms,
            mode=self.mode,
            coin=pos.coin,
            side=-pos.side,
            size=pos.size,
            limit_px=exit_px,
            order_type="paper_exit",
            reduce_only=True,
            status="FILLED",
            bar_t=bar_t,
        )
        record_fill(
            self.con,
            ts_ms=ts_ms,
            mode=self.mode,
            coin=pos.coin,
            side=-pos.side,
            size=pos.size,
            fill_px=exit_px,
            fee_usd=exit_fee,
            funding_usd=pos.funding_paid,
            pnl_usd=pnl,
            r_mult=r_mult,
            reason=reason,
            bar_t=bar_t,
        )
        record_position(
            self.con,
            ts_ms=ts_ms,
            mode=self.mode,
            coin=pos.coin,
            side=pos.side,
            size=0.0,
            entry_px=pos.entry_px,
            stop_px=pos.stop_px,
            risk_usd=pos.risk_usd,
            entry_bar_t=pos.entry_bar_t,
            status="CLOSED",
        )
        del self.positions[pos.coin]
        self._notify.send(fmt_exit(pos.coin, pos.side, r_mult, pnl, reason, self.mode))

    def step(self, now_ms: int | None = None) -> CycleSummary:
        """Execute one bar-close cycle across all configured coins."""
        ts = self._clock() if now_ms is None else now_ms
        entries = 0
        exits = 0
        skipped: list[str] = []
        marks: dict[str, float] = {}
        was_killed = self.guard.killed

        for coin in self.cfg.coins:
            # 1. Fetch newest closed bars & funding if a live/fake client is attached.
            if self.client is not None:
                try:
                    update(self.con, self.client, coin, self.cfg.interval, now_ms=ts)
                    backfill_funding(self.con, self.client, coin, now_ms=ts)
                except (RuntimeError, ParseError, OSError) as exc:
                    record_event(
                        self.con,
                        ts_ms=ts,
                        mode=self.mode,
                        kind="NETWORK_ERROR",
                        coin=coin,
                        detail=str(exc),
                    )

            bars = bars_from_db(self.con, coin, self.cfg.interval)
            if len(bars) > 0:
                marks[coin] = float(bars.c[-1])

            # 2. D14 freshness & gap check.
            fresh, code, detail = check_data_freshness(bars, self.cfg.interval, ts)
            if not fresh:
                record_event(
                    self.con, ts_ms=ts, mode=self.mode, kind=code, coin=coin, detail=detail
                )
                self._notify.send(fmt_stale_data(coin, code, detail, self.mode))
                skipped.append(coin)
                continue

            bar_t = int(bars.t[-1])
            if bar_processed(self.con, self.mode, coin, bar_t):
                continue

            sig = self._make_sig(bars, self.params)
            ref_px = self._ref_price(coin, float(bars.c[-1]))
            marks[coin] = ref_px

            # 3. Manage existing position on this closed bar.
            pos = self.positions.get(coin)
            if pos is not None:
                # Apply bar funding (D17)
                pay = pos.side * pos.size * float(bars.o[-1]) * float(bars.funding[-1])
                if pay != 0.0:
                    self.cash -= pay
                    pos = OpenPosition(
                        coin=pos.coin,
                        side=pos.side,
                        size=pos.size,
                        entry_px=pos.entry_px,
                        stop_px=pos.stop_px,
                        risk_usd=pos.risk_usd,
                        entry_bar_t=pos.entry_bar_t,
                        entry_fee=pos.entry_fee,
                        funding_paid=pos.funding_paid + pay,
                    )
                    self.positions[coin] = pos

                s = pos.side
                o_px, h_px, l_px = float(bars.o[-1]), float(bars.h[-1]), float(bars.l[-1])
                gap = bar_t > pos.entry_bar_t and (
                    (s == 1 and o_px <= pos.stop_px) or (s == -1 and o_px >= pos.stop_px)
                )
                hit = (s == 1 and l_px <= pos.stop_px) or (s == -1 and h_px >= pos.stop_px)
                step_ms = INTERVAL_MS[self.cfg.interval]
                held_bars = max(0, (bar_t - pos.entry_bar_t) // step_ms)
                sig_exit = (s == 1 and bool(sig.exit_long[-1])) or (
                    s == -1 and bool(sig.exit_short[-1])
                )
                time_exit = sig.max_hold is not None and held_bars >= sig.max_hold

                if gap:
                    self._close_position(ts, pos, o_px * (1 - self.slip * s), "stop_gap", bar_t)
                    exits += 1
                elif hit:
                    self._close_position(ts, pos, pos.stop_px * (1 - self.slip * s), "stop", bar_t)
                    exits += 1
                elif sig_exit:
                    self._close_position(ts, pos, ref_px * (1 - self.slip * s), "signal", bar_t)
                    exits += 1
                elif time_exit:
                    self._close_position(ts, pos, ref_px * (1 - self.slip * s), "time", bar_t)
                    exits += 1

            # 4. Consider new entry if flat.
            if coin not in self.positions and int(sig.side[-1]) != 0:
                side = int(sig.side[-1])
                stop_dist = float(sig.stop_dist[-1])
                eq_now = self.cash + self._unrealized(marks)
                ok_risk, risk_reason = self.guard.allow_entry(ts, eq_now, len(self.positions))
                if not ok_risk:
                    ev_kind = "KILL_SWITCH" if risk_reason == "kill_switch" else "RISK_BLOCKED"
                    record_event(
                        self.con,
                        ts_ms=ts,
                        mode=self.mode,
                        kind=ev_kind,
                        coin=coin,
                        detail=risk_reason,
                    )
                else:
                    sz_dec, ex_lev = COIN_META[coin]
                    entry_px = ref_px * (1 + self.slip * side)
                    stop_px = entry_px - side * stop_dist
                    sz = position_size(
                        self.cash,
                        self.cfg.risk_pct,
                        entry_px,
                        stop_px,
                        self.cfg.max_leverage,
                        sz_dec,
                        self.min_notional,
                    )
                    mmr = maintenance_margin_rate(ex_lev)
                    liq = liquidation_price(entry_px, side, self.cfg.max_leverage, mmr)
                    beyond = liq is not None and (
                        (side == 1 and stop_px <= liq) or (side == -1 and stop_px >= liq)
                    )
                    if not sz.ok:
                        record_event(
                            self.con,
                            ts_ms=ts,
                            mode=self.mode,
                            kind="RISK_BLOCKED",
                            coin=coin,
                            detail=sz.reason,
                        )
                    elif beyond:
                        record_event(
                            self.con,
                            ts_ms=ts,
                            mode=self.mode,
                            kind="RISK_BLOCKED",
                            coin=coin,
                            detail="stop_beyond_liq",
                        )
                    else:
                        entry_fee = self.taker_fee * sz.size * entry_px
                        self.cash -= entry_fee
                        new_pos = OpenPosition(
                            coin=coin,
                            side=side,
                            size=sz.size,
                            entry_px=entry_px,
                            stop_px=stop_px,
                            risk_usd=sz.risk_usd,
                            entry_bar_t=bar_t,
                            entry_fee=entry_fee,
                        )
                        self.positions[coin] = new_pos
                        record_order(
                            self.con,
                            ts_ms=ts,
                            mode=self.mode,
                            coin=coin,
                            side=side,
                            size=sz.size,
                            limit_px=entry_px,
                            order_type="paper_entry",
                            reduce_only=False,
                            status="FILLED",
                            bar_t=bar_t,
                        )
                        record_fill(
                            self.con,
                            ts_ms=ts,
                            mode=self.mode,
                            coin=coin,
                            side=side,
                            size=sz.size,
                            fill_px=entry_px,
                            fee_usd=entry_fee,
                            reason="entry",
                            bar_t=bar_t,
                        )
                        record_position(
                            self.con,
                            ts_ms=ts,
                            mode=self.mode,
                            coin=coin,
                            side=side,
                            size=sz.size,
                            entry_px=entry_px,
                            stop_px=stop_px,
                            risk_usd=sz.risk_usd,
                            entry_bar_t=bar_t,
                            status="OPEN",
                        )
                        self._notify.send(
                            fmt_entry(coin, side, sz.size, entry_px, stop_px, self.mode)
                        )
                        entries += 1

            mark_bar_processed(self.con, ts, self.mode, coin, bar_t)

        # 5. Update portfolio equity, sticky kill switch, snapshot, and heartbeat.
        unr = self._unrealized(marks)
        equity = self.cash + unr
        self.guard.on_equity(ts, equity)
        if self.guard.killed and not was_killed:
            dd_pct = (
                (self.guard.peak - equity) / self.guard.peak * 100.0
                if self.guard.peak > 0
                else self.cfg.max_drawdown_pct
            )
            record_event(
                self.con,
                ts_ms=ts,
                mode=self.mode,
                kind="KILL_SWITCH",
                detail=f"drawdown >= {self.cfg.max_drawdown_pct}% "
                f"(peak={self.guard.peak:.2f}, equity={equity:.2f})",
            )
            self._notify.send(fmt_kill_switch(dd_pct, self.guard.peak, equity, self.mode))
        record_equity(
            self.con,
            ts_ms=ts,
            mode=self.mode,
            cash=self.cash,
            unrealized=unr,
            equity=equity,
            peak=self.guard.peak,
            day_start_equity=self.guard.day_start_equity,
            killed=self.guard.killed,
        )
        record_event(
            self.con,
            ts_ms=ts,
            mode=self.mode,
            kind="HEARTBEAT",
            detail=f"equity={equity:.2f} open={len(self.positions)}",
        )
        return CycleSummary(
            ts_ms=ts,
            equity=equity,
            cash=self.cash,
            open_positions=len(self.positions),
            entries=entries,
            exits=exits,
            killed=self.guard.killed,
            skipped_coins=tuple(skipped),
        )

    def run_forever(self, max_cycles: int | None = None, wake_buffer_s: float = 5.0) -> int:
        """Run bar-close cycles continuously (or up to `max_cycles`), sleeping between bars."""
        step_ms = INTERVAL_MS[self.cfg.interval]
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            try:
                self.step()
            except Exception as exc:
                record_event(
                    self.con,
                    ts_ms=self._clock(),
                    mode=self.mode,
                    kind="CYCLE_ERROR",
                    detail=repr(exc),
                )
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            now = self._clock()
            next_bar_ms = ((now // step_ms) + 1) * step_ms
            wait_s = max(1.0, (next_bar_ms - now) / 1000.0 + wake_buffer_s)
            self._sleep(wait_s)
        return cycles
