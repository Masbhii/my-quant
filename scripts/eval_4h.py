"""Deterministic 4h evaluation strictly following pre-registration `docs/PREREG_4H.md`.

Evaluates:
- Family A (Baseline 4h):
  1. Fixed default parameters split into Clean Unseen (< 2026-05-19 UTC) vs Overlap (>= 2026-05-19).
  2. Full 4h Walk-Forward OOS (train=1500, test=500, embargo=48, seed=7, 200 coin-flip reps)
     with cumulative Bonferroni correction (D32, never reset).
- Family B (H1 Causal Symmetric Relative Funding Filter, 4h default params only):
  LONG iff funding_24h < rolling_q75(540); SHORT iff funding_24h > rolling_q25(540).
  Reports % baseline entries filtered (overall, long, short) and Unseen vs Overlap vs Full metrics.
"""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sauh.backtest import BtConfig, bars_from_db, run_backtest  # noqa: E402
from sauh.config import ALLOWED_COINS  # noqa: E402
from sauh.journal import (  # noqa: E402
    count_tested_combinations,
    init_journal,
    record_tested_combination,
)
from sauh.metrics import Summary, adjusted_t_threshold, evaluate_verdict, summarize  # noqa: E402
from sauh.store import connect  # noqa: E402
from sauh.strategies import STRATEGIES, Bars, Signals, apply_h1_funding_filter  # noqa: E402
from sauh.walkforward import (  # noqa: E402
    EvaluationReport,
    Fold,
    coin_flip_baseline,
    default_grid,
    evaluate_strategy,
)

COIN_META: dict[str, tuple[int, int]] = {
    "BTC": (5, 40),
    "ETH": (4, 25),
    "SOL": (2, 20),
    "HYPE": (2, 10),
}
UNSEEN_CUTOFF_MS = int(datetime(2026, 5, 19, 0, 0, tzinfo=UTC).timestamp() * 1000)
SEED = 7
TRAIN = 1500
TEST = 500
EMBARGO = 48
MIN_TRADES = 5
H1_SUM_BARS = 6
H1_ROLL_BARS = 540


def bt_config_for(coin: str) -> BtConfig:
    sz_dec, ex_lev = COIN_META[coin]
    return BtConfig(sz_decimals=sz_dec, exchange_max_leverage=ex_lev)


def git_commit_short() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def split_index_for_cutoff(bars: Bars, cutoff_ms: int = UNSEEN_CUTOFF_MS) -> int:
    return int(np.searchsorted(bars.t, cutoff_ms, side="left"))


def _se_from_trades(trades: list) -> float:
    n = len(trades)
    if n < 2:
        return 0.0
    r = np.array([t.r for t in trades], dtype=np.float64)
    return float(r.std(ddof=1) / math.sqrt(n))


def _mean_fee_slip_fund_r(trades: list, slippage_bps: float) -> tuple[float, float, float]:
    if not trades:
        return (0.0, 0.0, 0.0)
    slip = slippage_bps / 10_000.0
    fees, slips, funds = [], [], []
    for tr in trades:
        e_ref = tr.entry_px / (1.0 + slip * tr.side)
        x_ref = tr.exit_px if tr.reason == "tp" else tr.exit_px / (1.0 - slip * tr.side)
        slip_usd = tr.side * tr.size * ((x_ref - e_ref) - (tr.exit_px - tr.entry_px))
        fees.append(tr.fees / tr.risk_usd)
        slips.append(slip_usd / tr.risk_usd)
        funds.append(tr.funding / tr.risk_usd)
    return (float(np.mean(fees)), float(np.mean(slips)), float(np.mean(funds)))


@dataclass(frozen=True)
class WindowEval:
    summary: Summary
    se_r: float
    exp_5bps: float
    fee_r: float
    slip_r: float
    funding_r: float


def _eval_slice(bars: Bars, sig: Signals, a: int, b: int, cfg: BtConfig) -> WindowEval:
    res = run_backtest(bars.slice(a, b), sig.slice(a, b), cfg)
    s = summarize(res, cfg.equity0)
    se = _se_from_trades(res.trades)
    fee_r, slip_r, fund_r = _mean_fee_slip_fund_r(res.trades, cfg.slippage_bps)
    res5 = run_backtest(bars.slice(a, b), sig.slice(a, b), replace(cfg, slippage_bps=5.0))
    e5 = float(np.mean([t.r for t in res5.trades])) if res5.trades else 0.0
    return WindowEval(s, se, e5, fee_r, slip_r, fund_r)


@dataclass(frozen=True)
class FixedSplitRow:
    coin: str
    strategy: str
    unseen_bars: int
    overlap_bars: int
    unseen: WindowEval
    overlap: WindowEval


@dataclass(frozen=True)
class H1Row:
    coin: str
    strategy: str
    tested_m: int
    t_crit: float
    filtered_pct: float
    long_filtered_pct: float
    short_filtered_pct: float
    base_post_warmup: WindowEval
    h1_unseen: WindowEval
    h1_overlap: WindowEval
    h1_full: WindowEval
    coin_flip_p95: float
    verdict: str


def _fmt_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")


def render_4h_markdown(
    *,
    commit: str,
    bars_4h: dict[str, Bars],
    fixed_rows: list[FixedSplitRow],
    wf_reports: list[EvaluationReport],
    h1_rows: list[H1Row],
    n_reps: int,
) -> str:
    b_btc = bars_4h["BTC"]
    b_hype = bars_4h["HYPE"]
    lines: list[str] = [
        "# 4h Out-of-Sample & H1 Funding Filter Evaluation Results",
        "",
        f"- **Generated deterministically by:** `python scripts/eval_4h.py` "
        f"(git commit `{commit}`, seed `{SEED}`, coin-flip reps `{n_reps}`)",
        "- **Pre-registration:** [docs/PREREG_4H.md](PREREG_4H.md) "
        "(committed at `a697a96` before any `4h` run)",
        f"- **Data spans:** BTC/ETH/SOL `{len(b_btc)}` bars "
        f"(`{_fmt_utc(int(b_btc.t[0]))}` .. `{_fmt_utc(int(b_btc.t[-1]))}`); "
        f"HYPE `{len(b_hype)}` bars "
        f"(`{_fmt_utc(int(b_hype.t[0]))}` .. `{_fmt_utc(int(b_hype.t[-1]))}`)",
        "- **Unseen vs Overlap cutoff:** `2026-05-19 00:00 UTC` "
        "(start of the 208-day `1h` dataset)",
        "- **Cumulative Bonferroni family (D32):** counts all unique combinations ever tested "
        "per coin in SQLite (`1h` + `4h` Baseline + `4h` H1, never reset).",
        "",
        "---",
        "",
        "## Family A (View 1) — Fixed Default Params: Clean Unseen vs Overlap (Zero Tuning)",
        "",
        "Signals computed once causally on the full `4h` history, then sliced into Unseen "
        "(`t < 2026-05-19`) and Overlap (`t >= 2026-05-19`).",
        "",
        "| Coin | Strategy | Window | Bars | n | Win rate (95% Wilson) | Mean R (±SE) "
        "| t-stat | 5bps E[R] | Drag R (fee / slip / fund) |",
        "|---|---|---|---:|---:|---|---|---:|---:|---|",
    ]
    for r in fixed_rows:
        for wlbl, nbars, we in (
            ("Clean Unseen", r.unseen_bars, r.unseen),
            ("Overlap (1h)", r.overlap_bars, r.overlap),
        ):
            s = we.summary
            wr = (
                f"{s.win_rate * 100:.1f}% "
                f"[{s.win_rate_ci[0] * 100:.1f}%, {s.win_rate_ci[1] * 100:.1f}%]"
                if s.trades > 0
                else "n/a"
            )
            drag = f"{we.fee_r:.3f} / {we.slip_r:.3f} / {we.funding_r:+.3f}"
            lines.append(
                f"| {r.coin} | {r.strategy} | {wlbl} | {nbars} | {s.trades} | {wr} | "
                f"{s.expectancy_r:+.3f} (±{we.se_r:.3f}) | {s.t_stat:+.2f} | "
                f"{we.exp_5bps:+.3f} | {drag} |"
            )

    lines += [
        "",
        "---",
        "",
        "## Family A (View 2) — Full `4h` Walk-Forward OOS (Mechanical Verdict, D32)",
        "",
        f"Rolling folds: `train={TRAIN}` (~250 d), `test={TEST}` (~83 d), `embargo={EMBARGO}` "
        f"(8 d), `min_trades={MIN_TRADES}`, grids identical to `1h` (`donchian`: 18, "
        "`rsi_reversion`: 36).",
        "",
        "| Coin | Strategy | Folds | OOS n | Combos (m) | t_crit | Win rate (95% Wilson) "
        "| Expectancy R (95% boot CI) | t-stat | PF | Max DD | 5bps E[R] | Coin-flip p95 | B&H "
        "| Verdict |",
        "|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    wf_supported = 0
    for rep in wf_reports:
        s = rep.oos_summary
        e5 = next(c.expectancy_r for c in rep.costs if c.label == "taker_5bps")
        ci_s = (
            f"[{s.expectancy_ci[0]:+.3f}, {s.expectancy_ci[1]:+.3f}]" if s.trades > 0 else "[n/a]"
        )
        wr_s = (
            f"{s.win_rate * 100:.1f}% "
            f"[{s.win_rate_ci[0] * 100:.1f}%, {s.win_rate_ci[1] * 100:.1f}%]"
            if s.trades > 0
            else "n/a"
        )
        pf_s = "inf" if math.isinf(s.profit_factor) else f"{s.profit_factor:.2f}"
        if rep.verdict == "edge supported":
            wf_supported += 1
        lines.append(
            f"| {rep.coin} | {rep.strategy} | {rep.n_folds} | {s.trades} | "
            f"{rep.tested_combinations} | {rep.t_threshold:.2f} | {wr_s} | "
            f"{s.expectancy_r:+.3f} {ci_s} | {s.t_stat:+.2f} | {pf_s} | "
            f"{s.max_drawdown_pct:.1f}% | {e5:+.3f} | {rep.coin_flip.p95_r:+.3f} | "
            f"{rep.buy_hold_pct:+.1f}% | **{rep.verdict}** |"
        )

    lines += [
        "",
        "### Family A Cost Sensitivity (`4h` Walk-Forward OOS Expectancy in R, with `n`)",
        "",
        "| Coin | Strategy | taker 0bps | taker 2bps | taker 5bps | taker 10bps | maker 2bps |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for rep in wf_reports:
        cm = {c.label: c for c in rep.costs}

        def _fc(lbl: str, m: dict = cm) -> str:
            c = m[lbl]
            return f"{c.expectancy_r:+.3f} (n={c.trades})"

        lines.append(
            f"| {rep.coin} | {rep.strategy} | {_fc('taker_0bps')} | {_fc('taker_2bps')} | "
            f"{_fc('taker_5bps')} | {_fc('taker_10bps')} | {_fc('maker_2bps')} |"
        )

    lines += [
        "",
        "---",
        "",
        "## Family B — H1 Causal Symmetric Relative Funding Filter (`4h`, Default Params Only)",
        "",
        f"Filter: `funding_24h` = trailing {H1_SUM_BARS}-bar sum; causal {H1_ROLL_BARS}-bar (90 d) "
        "quartiles (`LONG` iff `< q75`, `SHORT` iff `> q25`). Post-warmup start = bar `545` "
        "(zero lookahead). Baseline comparison uses the identical post-warmup window.",
        "",
        "| Coin | Strategy | Filtered % (all / L / S) | Base post-warmup E[R] (n) "
        "| H1 Unseen E[R] (±SE, n) | H1 Overlap E[R] (±SE, n) "
        "| H1 Full E[R] (95% boot CI, n) | t (t_crit) | 5bps E[R] | Coin-flip p95 | Verdict |",
        "|---|---|---|---|---|---|---|---:|---:|---:|---|",
    ]
    h1_supported = 0
    for h in h1_rows:
        sf = h.h1_full.summary
        sb = h.base_post_warmup.summary
        su = h.h1_unseen.summary
        so = h.h1_overlap.summary
        ci_f = (
            f"[{sf.expectancy_ci[0]:+.3f}, {sf.expectancy_ci[1]:+.3f}]"
            if sf.trades > 0
            else "[n/a]"
        )
        if h.verdict == "edge supported":
            h1_supported += 1
        lines.append(
            f"| {h.coin} | {h.strategy}_h1 | "
            f"{h.filtered_pct:.1f}% ({h.long_filtered_pct:.1f}% / {h.short_filtered_pct:.1f}%) | "
            f"{sb.expectancy_r:+.3f} (n={sb.trades}) | "
            f"{su.expectancy_r:+.3f} (±{h.h1_unseen.se_r:.3f}, n={su.trades}) | "
            f"{so.expectancy_r:+.3f} (±{h.h1_overlap.se_r:.3f}, n={so.trades}) | "
            f"{sf.expectancy_r:+.3f} {ci_f} (n={sf.trades}) | "
            f"{sf.t_stat:+.2f} ({h.t_crit:.2f}) | {h.h1_full.exp_5bps:+.3f} | "
            f"{h.coin_flip_p95:+.3f} | **{h.verdict}** |"
        )

    total_sup = wf_supported + h1_supported
    lines += [
        "",
        "---",
        "",
        "## Pre-Committed Decision Outcome (`docs/PREREG_4H.md` Section 5)",
        "",
        f"- **Family A (`4h` Walk-Forward OOS):** `{wf_supported} / {len(wf_reports)}` "
        "`edge supported`.",
        f"- **Family B (`4h` H1 Funding Filter):** `{h1_supported} / {len(h1_rows)}` "
        "`edge supported`.",
        "- **Action per pre-registration:** "
        + (
            "Advance only the supported pair(s) that are also positive in the Clean Unseen "
            "Window to the 14-day testnet soak."
            if total_sup > 0
            else '**Zero pairs passed (`edge supported = 0`). Keep `mode = "live"` disabled, '
            "do not tune parameters or add filters to rescue `donchian` / `rsi_reversion`, and "
            "close the single-asset `1h/4h` research milestone honestly.**"
        ),
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pre-registered 4h evaluation (PREREG_4H.md)")
    ap.add_argument("--db", default=str(REPO_ROOT / "data" / "sauh.db"))
    ap.add_argument("--out", default=str(REPO_ROOT / "docs" / "RESULTS_4H.md"))
    ap.add_argument("--n-reps", type=int, default=200)
    args = ap.parse_args(argv)

    con = connect(str(Path(args.db)))
    try:
        init_journal(con)
        bars_4h = {c: bars_from_db(con, c, "4h") for c in ALLOWED_COINS}
        now_ms = int(datetime.now(UTC).timestamp() * 1000)

        # 1. Record all pre-registered 4h combinations upfront (cumulative D32 counter).
        for coin in ALLOWED_COINS:
            for strategy in ("donchian", "rsi_reversion"):
                for p in default_grid(strategy):
                    record_tested_combination(
                        con, coin=coin, strategy=strategy, interval="4h", params=p, ts_ms=now_ms
                    )
                record_tested_combination(
                    con,
                    coin=coin,
                    strategy=f"{strategy}_h1",
                    interval="4h",
                    params={"sum_bars": H1_SUM_BARS, "roll_bars": H1_ROLL_BARS},
                    ts_ms=now_ms,
                )
        tested_counts = {c: count_tested_combinations(con, c) for c in ALLOWED_COINS}
    finally:
        con.close()

    fixed_rows: list[FixedSplitRow] = []
    wf_reports: list[EvaluationReport] = []
    h1_rows: list[H1Row] = []

    for coin in ALLOWED_COINS:
        bars = bars_4h[coin]
        cfg = bt_config_for(coin)
        split_i = split_index_for_cutoff(bars, UNSEEN_CUTOFF_MS)
        m_coin = tested_counts[coin]
        t_crit = adjusted_t_threshold(m_coin)

        for strategy in ("donchian", "rsi_reversion"):
            # Family A View 1: Fixed default params, Unseen vs Overlap
            base_sig = STRATEGIES[strategy](bars)
            unseen_ev = _eval_slice(bars, base_sig, 0, split_i, cfg)
            overlap_ev = _eval_slice(bars, base_sig, split_i, len(bars), cfg)
            fixed_rows.append(
                FixedSplitRow(
                    coin=coin,
                    strategy=strategy,
                    unseen_bars=split_i,
                    overlap_bars=len(bars) - split_i,
                    unseen=unseen_ev,
                    overlap=overlap_ev,
                )
            )

            # Family A View 2: Full 4h Walk-Forward OOS
            wf = evaluate_strategy(
                bars,
                coin=coin,
                strategy=strategy,
                interval="4h",
                cfg=cfg,
                train=TRAIN,
                test=TEST,
                embargo=EMBARGO,
                min_trades=MIN_TRADES,
                n_reps=args.n_reps,
                seed=SEED,
                tested_combinations=m_coin,
            )
            wf_reports.append(wf)

            # Family B: H1 causal symmetric relative funding filter (default params)
            h1_sig, fstats = apply_h1_funding_filter(
                bars, base_sig, sum_bars=H1_SUM_BARS, roll_bars=H1_ROLL_BARS
            )
            warmup_start = H1_SUM_BARS - 1 + H1_ROLL_BARS  # 545
            base_post = _eval_slice(bars, base_sig, warmup_start, len(bars), cfg)
            h1_unseen = _eval_slice(bars, h1_sig, warmup_start, split_i, cfg)
            h1_overlap = _eval_slice(bars, h1_sig, split_i, len(bars), cfg)
            h1_full = _eval_slice(bars, h1_sig, warmup_start, len(bars), cfg)
            cf_h1 = coin_flip_baseline(
                bars,
                strategy,
                [Fold((0, warmup_start), (warmup_start, len(bars)))],
                cfg,
                h1_full.summary.trades,
                n_reps=args.n_reps,
                seed=SEED,
            )
            v_h1 = evaluate_verdict(
                h1_full.summary, h1_full.exp_5bps, cf_h1.p95_r, n_combinations=m_coin
            )
            h1_rows.append(
                H1Row(
                    coin=coin,
                    strategy=strategy,
                    tested_m=m_coin,
                    t_crit=t_crit,
                    filtered_pct=fstats["filtered_pct"],
                    long_filtered_pct=fstats["long_filtered_pct"],
                    short_filtered_pct=fstats["short_filtered_pct"],
                    base_post_warmup=base_post,
                    h1_unseen=h1_unseen,
                    h1_overlap=h1_overlap,
                    h1_full=h1_full,
                    coin_flip_p95=cf_h1.p95_r,
                    verdict=v_h1,
                )
            )

    md = render_4h_markdown(
        commit=git_commit_short(),
        bars_4h=bars_4h,
        fixed_rows=fixed_rows,
        wf_reports=wf_reports,
        h1_rows=h1_rows,
        n_reps=args.n_reps,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8", newline="\n")
    wf_sup = sum(1 for r in wf_reports if r.verdict == "edge supported")
    h1_sup = sum(1 for h in h1_rows if h.verdict == "edge supported")
    print(f"Wrote {out_path} (WF supported={wf_sup}/8, H1 supported={h1_sup}/8)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
