# Backtest Engine Conventions

`sauh/backtest.py` implements a single-asset, one-position-at-a-time (D1), bar-based backtest engine.
No semantics from the reference specification (Appendix B) were altered.

---

## Execution Conventions (verbatim from `sauh/backtest.py`)

- A signal computed at the close of bar `i` is executed at the **OPEN** of bar `i + 1` (D2).
- Entry and exit slippage are adverse (`entry = o * (1 + slip * side)`, adverse exit `px * (1 - slip * side)`).
- Fees: **taker** (`0.045%` default, D5) on entry, stops, gap stops, time stops, signal exits, and end-of-file exits; **maker** (`0.015%` default) on take profit.
- **Stop and take profit inside one bar:** the stop wins (pessimistic, D6).
- **Gap through the stop:** if a position opened on an earlier bar (`entry_i < i`) opens beyond its stop, it fills at the bar open (with adverse slippage, reason `stop_gap`), not at the stop price (D6).
- **Funding** is charged for every bar in which the position exists at the bar open, using the bar-open price as the oracle approximation (D17). Longs pay when the rate is positive (`pay = side * size * o * bars.funding[i]`).
- **Equity** is realized cash plus mark-to-market at the bar close (`cash + side * size * (c - entry)`).

---

## Bar-by-Bar Order of Operations (bar `i`)

1. **Signal exit:** if a position is open and `exit_flag` was set on bar `i - 1`, close at `o` (adverse slippage, taker fee, reason `signal`).
2. **Pending entry:** if flat and a signal was pending from bar `i - 1`, size at `entry = o * (1 + slip * side)` with `stop = entry - side * pending_dist`:
   - `position_size` computes `risk_usd / stop_dist`, caps notional at `cash * max_leverage`, floors to `sz_decimals`, and rejects below `min_notional` (D7).
   - `liquidation_price` checks D8 (`mmr = 1 / (2 * exchange_max_leverage)`); trades whose stop lies at or beyond liquidation are rejected (`stop_beyond_liq`).
   - Entry taker fee is deducted from `cash` immediately.
3. **Funding & intraday exits** (if a position is open):
   - Increment `bars_in_market`, charge `pay = side * size * o * bars.funding[i]` from `cash`.
   - Evaluate exits in strict priority order: `stop_gap` -> `stop` -> `tp` (maker fee) -> `time` (`i - entry_i >= max_hold`, closed at `c` with adverse slippage, taker fee).
4. **End-of-bar signal generation** (using bar `i` close only):
   - If in a position, set `exit_flag` if `exit_long[i]` (long) or `exit_short[i]` (short).
   - Else if `sig.side[i] != 0` and `i + 1 < n`, queue `pending` for bar `i + 1` open. Signals on the last bar (`i == n - 1`) are skipped.
5. **End-of-file close & MTM:** on `i == n - 1`, any remaining open position closes at `c` (adverse slippage, taker fee, reason `eof`). Record `equity[i] = cash + mtm`.

---

## Funding Alignment (`bars_from_candles` / `bars_from_db`)

Hourly funding observations are aligned to candle bars using `numpy.searchsorted`:
- A funding point at timestamp `t` belongs to the bar whose closed interval `[open, close_t]` contains `t` (`open <= t <= close_t`).
- Multi-hour bars (`4h`, `1d`) sum all funding points inside `[open, close_t]` via prefix sums in `O(N log M)`.
- Funding points outside all bars are ignored; funding while flat is never charged.

---

## Verification

| Check | Test file |
|---|---|
| Exact fee/R arithmetic, next-open, short mirror, stop-before-TP, maker TP, gap fill, funding sign, time/signal/EOF exits, rejections, liquidation guard | `tests/test_backtest.py` |
| Equity conservation & one-position-at-a-time on random walks; no-lookahead by prefix truncation | `tests/test_backtest.py` |
| Hand-computed `bars_from_db` funding alignment (4h multi-point, boundaries, jitter, out-of-range) | `tests/test_engine_phase3.py` |
| Hand-verifiable trade on real captured BTC `1h` fixture + real funding | `tests/test_engine_phase3.py` |
| Independent bar-by-bar equity recomputation from trade list (`atol=1e-6`) on fixture and full 5,000-bar `data/sauh.db` (BTC, ETH, SOL, HYPE) | `tests/test_engine_phase3.py` |
| Price scale invariance (linear PnL scaling + identical R-multiples) | `tests/test_engine_phase3.py` |
| Appendix E edge cases (last-bar signal skipped, flat funding = 0, warm-up NaNs = no signal) | `tests/test_engine_phase3.py` |
