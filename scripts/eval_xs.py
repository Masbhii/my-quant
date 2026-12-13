"""Deterministic cross-sectional evaluation strictly following `docs/PREREG_XS.md`.

Evaluates the 6 pre-registered hypotheses (`xs_mom_{7,14,30}d` and `xs_rev_{7,14,30}d`) on
aligned 4h data (`BTC, ETH, SOL, HYPE`) with weekly Monday 00:00 UTC rebalancing, exact
delta-turnover fees/slippage, real hourly funding, First-Half vs Second-Half stability split,
cost sensitivity (0/2/5/10 bps taker + 2 bps maker), and 200-rep seeded random-pair baseline.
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
from sauh.config import ALLOWED_COINS  # noqa: E402
from sauh.metrics import adjusted_t_threshold  # noqa: E402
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

SEED = 7
M_XS = 6  # pre-registered family size in docs/PREREG_XS.md
HYPOTHESES: tuple[tuple[str, int, int], ...] = (
    ("xs_mom_7d", 42, 1),
    ("xs_mom_14d", 84, 1),
    ("xs_mom_30d", 180, 1),
    ("xs_rev_7d", 42, -1),
    ("xs_rev_14d", 84, -1),
    ("xs_rev_30d", 180, -1),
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


@dataclass(frozen=True)
class XsEvalRow:
    name: str
    lookback_bars: int
    direction: int
    full: XsSummary
    half1_mean_pct: float
    half1_se_pct: float
    half1_n: int
    half2_mean_pct: float
    half2_se_pct: float
    half2_n: int
    costs: dict[str, tuple[float, int]]  # label -> (mean_weekly_ret_pct, n_periods)
    rand_median_pct: float
    rand_p95_pct: float
    t_crit: float
    verdict: str


def _mean_se(arr: np.ndarray) -> tuple[float, float]:
    n = len(arr)
    if n == 0:
        return (0.0, 0.0)
    mean = float(arr.mean())
    se = float(arr.std(ddof=1) / math.sqrt(n)) if n >= 2 else 0.0
    return (mean, se)


def evaluate_all_xs(panel: AlignedPanel, cfg: XsConfig, n_reps: int = 200) -> list[XsEvalRow]:
    t_crit = adjusted_t_threshold(M_XS)
    # Cache random-pair baseline per lookback_bars (identical entry schedule for mom & rev)
    rand_cache: dict[int, tuple[float, float]] = {}
    rows: list[XsEvalRow] = []

    cost_scenarios = [
        ("taker_0bps", replace(cfg, slippage_bps=0.0)),
        ("taker_2bps", replace(cfg, slippage_bps=2.0)),
        ("taker_5bps", replace(cfg, slippage_bps=5.0)),
        ("taker_10bps", replace(cfg, slippage_bps=10.0)),
        ("maker_2bps", replace(cfg, fee_rate=0.00015, slippage_bps=2.0)),
    ]

    for name, lb, direction in HYPOTHESES:
        if lb not in rand_cache:
            rand_cache[lb] = random_pair_baseline(panel, lb, cfg, n_reps=n_reps, seed=SEED)
        rand_med, rand_p95 = rand_cache[lb]

        weights = compute_xs_targets(panel, lookback_bars=lb, direction=direction)
        res = run_xs_backtest(panel, weights, cfg)
        s = summarize_xs(res, cfg.equity0, seed=SEED)

        pr = res.period_returns_pct
        mid = len(pr) // 2
        h1_m, h1_se = _mean_se(pr[:mid])
        h2_m, h2_se = _mean_se(pr[mid:])

        costs: dict[str, tuple[float, int]] = {}
        for lbl, scfg in cost_scenarios:
            cres = run_xs_backtest(panel, weights, scfg)
            cmean = float(cres.period_returns_pct.mean()) if len(cres.period_returns_pct) else 0.0
            costs[lbl] = (cmean, len(cres.period_returns_pct))

        mean_5bps = costs["taker_5bps"][0]
        passed = (
            s.periods > 0
            and math.isfinite(s.ci_lo_pct)
            and s.ci_lo_pct > 0.0
            and s.t_stat > t_crit
            and mean_5bps > 0.0
            and s.mean_ret_pct > rand_p95
        )
        verdict = "edge supported" if passed else "not supported"

        rows.append(
            XsEvalRow(
                name=name,
                lookback_bars=lb,
                direction=direction,
                full=s,
                half1_mean_pct=h1_m,
                half1_se_pct=h1_se,
                half1_n=mid,
                half2_mean_pct=h2_m,
                half2_se_pct=h2_se,
                half2_n=len(pr) - mid,
                costs=costs,
                rand_median_pct=rand_med,
                rand_p95_pct=rand_p95,
                t_crit=t_crit,
                verdict=verdict,
            )
        )
    return rows


def render_xs_markdown(
    *,
    commit: str,
    panel: AlignedPanel,
    rows: list[XsEvalRow],
    bh_pct: float,
    n_reps: int,
) -> str:
    days = (int(panel.t[-1]) - int(panel.t[0])) / 86_400_000.0
    t_crit = adjusted_t_threshold(M_XS)
    lines: list[str] = [
        "# Cross-Sectional Relative Strength Evaluation Results (`4h`, Market-Neutral)",
        "",
        f"- **Generated deterministically by:** `python scripts/eval_xs.py` "
        f"(git commit `{commit}`, seed `{SEED}`, random-pair reps `{n_reps}`, read-only SQLite)",
        "- **Pre-registration:** [docs/PREREG_XS.md](PREREG_XS.md) "
        "(committed at `e635749` before implementation)",
        f"- **Aligned universe:** `{panel.coins}`, `{panel.n_bars}` common `4h` bars "
        f"(`{_fmt_utc(int(panel.t[0]))}` .. `{_fmt_utc(int(panel.t[-1]))}`, "
        f"{days:.1f} days, 100% real hourly funding)",
        f"- **Equal-weight Buy & Hold (4 coins):** `{bh_pct:+.1f}%` (beta reference only)",
        f"- **Mechanical verdict rule (`m_xs = {M_XS}`, Bonferroni `t_crit = {t_crit:.2f}`):** "
        "`edge supported` iff 95% boot CI lo > 0 AND `t > 2.64` AND `5bps > 0` AND "
        "`mean > random_pair_p95`.",
        "",
        "## Headline Table (Weekly Net Period Returns, `equity0=$200`, "
        "`1.0x` Gross = `0.5x L + 0.5x S`)",
        "",
        "| Strategy | Weeks n | Mean Wk% (±SE) | 95% Boot CI | t-stat (crit) | WR% | Max DD% "
        "| Total Ret% | 5bps Wk% | Rand p95% | Avg Turn | Verdict |",
        "|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    supported = 0
    for r in rows:
        s = r.full
        if r.verdict == "edge supported":
            supported += 1
        lines.append(
            f"| `{r.name}` | {s.periods} | {s.mean_ret_pct:+.3f}% (±{s.se_ret_pct:.3f}%) | "
            f"[{s.ci_lo_pct:+.3f}%, {s.ci_hi_pct:+.3f}%] | {s.t_stat:+.2f} ({r.t_crit:.2f}) | "
            f"{s.win_rate * 100:.1f}% | {s.max_drawdown_pct:.1f}% | {s.total_return_pct:+.1f}% | "
            f"{r.costs['taker_5bps'][0]:+.3f}% | {r.rand_p95_pct:+.3f}% | "
            f"{s.avg_turnover_x:.2f}x | **{r.verdict}** |"
        )

    lines += [
        "",
        f"**Overall finding:** `{supported} / {len(rows)}` hypotheses passed (`edge supported`). "
        + (
            "Live trading remains disabled until Tahap 3–5 soak gates pass."
            if supported > 0
            else "**Zero hypotheses passed (`not supported` across all 6 pre-registered "
            "cross-sectional rules). Live trading remains disabled.**"
        ),
        "",
        "## Stability Split (First Half vs Second Half) & Cost Breakdown ($)",
        "",
        "| Strategy | First Half Wk% (±SE, n) | Second Half Wk% (±SE, n) "
        "| Fees ($) | Slippage ($) | Funding ($) |",
        "|---|---|---|---:|---:|---:|",
    ]
    for r in rows:
        s = r.full
        lines.append(
            f"| `{r.name}` | {r.half1_mean_pct:+.3f}% (±{r.half1_se_pct:.3f}%, n={r.half1_n}) | "
            f"{r.half2_mean_pct:+.3f}% (±{r.half2_se_pct:.3f}%, n={r.half2_n}) | "
            f"${s.fees_usd:.2f} | ${s.slippage_usd:.2f} | ${s.funding_usd:+.2f} |"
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
            f"| `{r.name}` | {c['taker_0bps'][0]:+.3f}% | {c['taker_2bps'][0]:+.3f}% | "
            f"{c['taker_5bps'][0]:+.3f}% | {c['taker_10bps'][0]:+.3f}% | "
            f"{c['maker_2bps'][0]:+.3f}% |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pre-registered cross-sectional 4h evaluation")
    ap.add_argument("--db", default=str(REPO_ROOT / "data" / "sauh.db"))
    ap.add_argument("--out", default=str(REPO_ROOT / "docs" / "RESULTS_XS.md"))
    ap.add_argument("--n-reps", type=int, default=200)
    args = ap.parse_args(argv)

    db_path = Path(args.db)
    con = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        bars_map = {c: bars_from_db(con, c, "4h") for c in ALLOWED_COINS}
    finally:
        con.close()

    panel = align_bars(bars_map, ALLOWED_COINS)
    cfg = XsConfig(
        equity0=200.0,
        gross_leverage=1.0,
        fee_rate=0.00045,
        slippage_bps=2.0,
        sz_decimals=(5, 4, 2, 2),
        min_notional=10.0,
    )
    rows = evaluate_all_xs(panel, cfg, n_reps=args.n_reps)
    bh_pct = equal_weight_bh_return_pct(panel, start_bar=0)
    md = render_xs_markdown(
        commit=git_commit_short(),
        panel=panel,
        rows=rows,
        bh_pct=bh_pct,
        n_reps=args.n_reps,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8", newline="\n")
    sup = sum(1 for r in rows if r.verdict == "edge supported")
    print(f"Wrote {out_path} ({len(rows)} hypotheses, edge supported={sup}/{len(rows)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
