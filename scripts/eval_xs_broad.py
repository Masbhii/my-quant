"""Pre-registered 12-coin Cross-Sectional Relative Strength evaluation (`docs/PREREG_XS_BROAD.md`).

Stage 1 screening: 12 liquid perps (`BTC, ETH, SOL, XRP, NEAR, AAVE, ENA, STRK, UNI, DOGE, BNB,
kPEPE`), Top-3 Long / Bottom-3 Short (`K = 3`), weekly Monday 00:00 UTC rebalance on aligned 4h
bars (~833 days / ~118 weeks), exact delta-turnover taker fees + slippage, 200-rep random 3-vs-3
baseline, `funding = 0` for clean Stage 1 screening. Any hypothesis passing Stage 1 requires
Stage 2 full real funding backfill before it can be declared `edge supported`.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sauh.backtest import bars_from_db  # noqa: E402
from sauh.collector import DEFAULT_WEIGHT_PER_MIN, backfill  # noqa: E402
from sauh.hl_info import MAINNET_URL, InfoClient, RateLimiter, urllib_transport  # noqa: E402
from sauh.metrics import adjusted_t_threshold  # noqa: E402
from sauh.store import connect, load_candles, upsert_candles  # noqa: E402
from sauh.strategies import Bars  # noqa: E402
from sauh.xs_backtest import (  # noqa: E402
    AlignedPanel,
    XsConfig,
    XsSummary,
    align_bars,
    compute_xs_targets,
    equal_weight_bh_return_pct,
    random_pair_baseline,
    run_xs_backtest,
    summarize_xs,
)

# Pre-registered top 12 liquid perps with full 5,000-bar 4h history (docs/PREREG_XS_BROAD.md).
BROAD_COINS: tuple[str, ...] = (
    "BTC",
    "ETH",
    "SOL",
    "XRP",
    "NEAR",
    "AAVE",
    "ENA",
    "STRK",
    "UNI",
    "DOGE",
    "BNB",
    "kPEPE",
)
BROAD_SZ_DECIMALS: tuple[int, ...] = (5, 4, 2, 0, 1, 2, 0, 1, 1, 0, 3, 0)
TOP_K = 3
SEED = 7
M_XS = 6
HYPOTHESES: tuple[tuple[str, int, int], ...] = (
    ("xs12_mom_7d", 42, 1),
    ("xs12_mom_14d", 84, 1),
    ("xs12_mom_30d", 180, 1),
    ("xs12_rev_7d", 42, -1),
    ("xs12_rev_14d", 84, -1),
    ("xs12_rev_30d", 180, -1),
)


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


def _fmt_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")


def collect_broad_4h(db_path: Path, core_db: Path) -> None:
    """Populate `data/xs_broad.db` with 4h candles for all 12 coins (rate-limited <= 500/min)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    dst = connect(str(db_path))
    limiter = RateLimiter(DEFAULT_WEIGHT_PER_MIN)
    client = InfoClient(urllib_transport(MAINNET_URL, timeout=30.0), limiter=limiter)

    try:
        # Copy BTC, ETH, SOL from core DB if already present to save API weight
        if core_db.exists():
            src = sqlite3.connect(f"file:{core_db.resolve().as_posix()}?mode=ro", uri=True)
            try:
                for coin in ("BTC", "ETH", "SOL"):
                    c4 = load_candles(src, coin, "4h")
                    if c4:
                        upsert_candles(dst, c4)
            finally:
                src.close()

        for coin in BROAD_COINS:
            existing = load_candles(dst, coin, "4h")
            if len(existing) >= 4900:
                continue
            n = backfill(dst, client, coin, "4h")
            print(f"collected {coin:6s} 4h: {n} closed bars (weight={limiter.total_acquired:.0f})")
    finally:
        dst.close()


@dataclass(frozen=True)
class BroadEvalRow:
    name: str
    lookback_bars: int
    full: XsSummary
    half1_mean_pct: float
    half1_se_pct: float
    half1_n: int
    half2_mean_pct: float
    half2_se_pct: float
    half2_n: int
    costs: dict[str, float]
    rand_p95_pct: float
    t_crit: float
    stage1_verdict: str


def _mean_se(arr: np.ndarray) -> tuple[float, float]:
    n = len(arr)
    if n == 0:
        return (0.0, 0.0)
    mean = float(arr.mean())
    se = float(arr.std(ddof=1) / math.sqrt(n)) if n >= 2 else 0.0
    return (mean, se)


def evaluate_broad(panel: AlignedPanel, cfg: XsConfig, n_reps: int = 200) -> list[BroadEvalRow]:
    t_crit = adjusted_t_threshold(M_XS)
    rand_cache: dict[int, tuple[float, float]] = {}
    cost_scenarios = [
        ("taker_0bps", replace(cfg, slippage_bps=0.0)),
        ("taker_2bps", replace(cfg, slippage_bps=2.0)),
        ("taker_5bps", replace(cfg, slippage_bps=5.0)),
        ("taker_10bps", replace(cfg, slippage_bps=10.0)),
        ("maker_2bps", replace(cfg, fee_rate=0.00015, slippage_bps=2.0)),
    ]
    rows: list[BroadEvalRow] = []
    for name, lb, direction in HYPOTHESES:
        if lb not in rand_cache:
            rand_cache[lb] = random_pair_baseline(
                panel, lb, cfg, n_reps=n_reps, seed=SEED, top_k=TOP_K
            )
        _, rand_p95 = rand_cache[lb]
        w = compute_xs_targets(panel, lookback_bars=lb, direction=direction, top_k=TOP_K)
        res = run_xs_backtest(panel, w, cfg)
        s = summarize_xs(res, cfg.equity0, seed=SEED)
        pr = res.period_returns_pct
        mid = len(pr) // 2
        h1_m, h1_se = _mean_se(pr[:mid])
        h2_m, h2_se = _mean_se(pr[mid:])

        costs: dict[str, float] = {}
        for lbl, scfg in cost_scenarios:
            cr = run_xs_backtest(panel, w, scfg)
            costs[lbl] = float(cr.period_returns_pct.mean()) if len(cr.period_returns_pct) else 0.0

        passed_s1 = (
            s.periods > 0
            and math.isfinite(s.ci_lo_pct)
            and s.ci_lo_pct > 0.0
            and s.t_stat > t_crit
            and costs["taker_5bps"] > 0.0
            and s.mean_ret_pct > rand_p95
        )
        verdict = "PASS_STAGE1 (needs Stage 2 funding)" if passed_s1 else "not supported"
        rows.append(
            BroadEvalRow(
                name=name,
                lookback_bars=lb,
                full=s,
                half1_mean_pct=h1_m,
                half1_se_pct=h1_se,
                half1_n=mid,
                half2_mean_pct=h2_m,
                half2_se_pct=h2_se,
                half2_n=len(pr) - mid,
                costs=costs,
                rand_p95_pct=rand_p95,
                t_crit=t_crit,
                stage1_verdict=verdict,
            )
        )
    return rows


def render_broad_markdown(
    *, commit: str, panel: AlignedPanel, rows: list[BroadEvalRow], bh_pct: float, n_reps: int
) -> str:
    days = (int(panel.t[-1]) - int(panel.t[0])) / 86_400_000.0
    t_crit = adjusted_t_threshold(M_XS)
    lines: list[str] = [
        "# 12-Coin Cross-Sectional Relative Strength Results (`4h`, Top-3 / Bottom-3, Stage 1)",
        "",
        f"- **Generated deterministically by:** `python scripts/eval_xs_broad.py` "
        f"(git commit `{commit}`, seed `{SEED}`, random 3-vs-3 reps `{n_reps}`)",
        "- **Pre-registration:** [docs/PREREG_XS_BROAD.md](PREREG_XS_BROAD.md) "
        "(committed at `0e91bc2` before collection or evaluation)",
        f"- **Aligned universe (12 coins):** `{panel.coins}`, `{panel.n_bars}` common `4h` bars "
        f"(`{_fmt_utc(int(panel.t[0]))}` .. `{_fmt_utc(int(panel.t[-1]))}`, {days:.1f} days)",
        f"- **Equal-weight Buy & Hold (12 coins):** `{bh_pct:+.1f}%` (beta reference only)",
        "- **Stage 1 caveat:** `funding = 0` for clean screening; survivorship bias present "
        "(coins selected by 2026-12-13 volume). Any `PASS_STAGE1` requires Stage 2 real funding "
        "backfill before it can be declared `edge supported`.",
        f"- **Mechanical gate (`m = {M_XS}`, Bonferroni `t_crit = {t_crit:.2f}`):** "
        "95% boot CI lo > 0 AND `t > 2.64` AND `5bps > 0` AND `mean > rand_p95`.",
        "",
        "## Headline Table (Weekly Net Returns, `equity0=$200`, "
        "`K=3` Long + `K=3` Short = `1.0x` Gross)",
        "",
        "| Strategy | Weeks n | Mean Wk% (±SE) | Weekly SD% | 95% Boot CI | t-stat (crit) "
        "| WR% | Max DD% | Total Ret% | 5bps Wk% | Rand p95% | Avg Turn | Verdict |",
        "|---|---:|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    n_pass = 0
    for r in rows:
        s = r.full
        wk_sd = s.se_ret_pct * math.sqrt(s.periods) if s.periods >= 2 else 0.0
        if r.stage1_verdict.startswith("PASS"):
            n_pass += 1
        lines.append(
            f"| `{r.name}` | {s.periods} | {s.mean_ret_pct:+.3f}% (±{s.se_ret_pct:.3f}%) | "
            f"{wk_sd:.2f}% | [{s.ci_lo_pct:+.3f}%, {s.ci_hi_pct:+.3f}%] | "
            f"{s.t_stat:+.2f} ({r.t_crit:.2f}) | {s.win_rate * 100:.1f}% | "
            f"{s.max_drawdown_pct:.1f}% | {s.total_return_pct:+.1f}% | "
            f"{r.costs['taker_5bps']:+.3f}% | {r.rand_p95_pct:+.3f}% | "
            f"{s.avg_turnover_x:.2f}x | **{r.stage1_verdict}** |"
        )

    lines += [
        "",
        f"**Overall Stage 1 finding:** `{n_pass} / {len(rows)}` passed Stage 1. "
        + (
            "Proceed to Stage 2 real funding backfill for confirmation."
            if n_pass > 0
            else "**Zero hypotheses passed even before funding costs (`not supported` across all "
            "6 rules). Stage 2 funding backfill is skipped per pre-registration.**"
        ),
        "",
        "## Stability Split (First Half vs Second Half) & Costs ($)",
        "",
        "| Strategy | First Half Wk% (±SE, n) | Second Half Wk% (±SE, n) "
        "| Fees ($) | Slippage ($) |",
        "|---|---|---|---:|---:|",
    ]
    for r in rows:
        s = r.full
        lines.append(
            f"| `{r.name}` | {r.half1_mean_pct:+.3f}% (±{r.half1_se_pct:.3f}%, n={r.half1_n}) | "
            f"{r.half2_mean_pct:+.3f}% (±{r.half2_se_pct:.3f}%, n={r.half2_n}) | "
            f"${s.fees_usd:.2f} | ${s.slippage_usd:.2f} |"
        )

    lines += [
        "",
        "## Cost Sensitivity (Mean Weekly Net Return %)",
        "",
        "| Strategy | taker 0bps | taker 2bps | taker 5bps | taker 10bps | maker 2bps |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        c = r.costs
        lines.append(
            f"| `{r.name}` | {c['taker_0bps']:+.3f}% | {c['taker_2bps']:+.3f}% | "
            f"{c['taker_5bps']:+.3f}% | {c['taker_10bps']:+.3f}% | {c['maker_2bps']:+.3f}% |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="12-coin cross-sectional 4h evaluation (Stage 1)")
    ap.add_argument("--db", default=str(REPO_ROOT / "data" / "xs_broad.db"))
    ap.add_argument("--core-db", default=str(REPO_ROOT / "data" / "sauh.db"))
    ap.add_argument("--out", default=str(REPO_ROOT / "docs" / "RESULTS_XS_BROAD.md"))
    ap.add_argument("--collect", action="store_true", help="collect 4h candles for 12 coins first")
    ap.add_argument("--n-reps", type=int, default=200)
    args = ap.parse_args(argv)

    db_path = Path(args.db)
    if args.collect:
        collect_broad_4h(db_path, Path(args.core_db))

    con = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        bars_map: dict[str, Bars] = {}
        for coin in BROAD_COINS:
            b = bars_from_db(con, coin, "4h")
            # Stage 1 pre-funding screening: zero funding across all 12 coins for apples-to-apples
            bars_map[coin] = Bars(b.t, b.o, b.h, b.l, b.c, np.zeros(len(b), dtype=np.float64))
    finally:
        con.close()

    panel = align_bars(bars_map, BROAD_COINS)
    cfg = XsConfig(
        equity0=200.0,
        gross_leverage=1.0,
        fee_rate=0.00045,
        slippage_bps=2.0,
        sz_decimals=BROAD_SZ_DECIMALS,
        min_notional=10.0,
    )
    rows = evaluate_broad(panel, cfg, n_reps=args.n_reps)
    bh_pct = equal_weight_bh_return_pct(panel, start_bar=0)
    md = render_broad_markdown(
        commit=git_commit_short(),
        panel=panel,
        rows=rows,
        bh_pct=bh_pct,
        n_reps=args.n_reps,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8", newline="\n")
    n_pass = sum(1 for r in rows if r.stage1_verdict.startswith("PASS"))
    print(f"Wrote {out_path} ({panel.n_bars} bars, Stage 1 pass={n_pass}/{len(rows)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
