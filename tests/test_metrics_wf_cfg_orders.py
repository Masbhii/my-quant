import numpy as np
import pytest

from sauh.backtest import BtConfig
from sauh.config import ConfigError, live_allowed, parse_config
from sauh.metrics import bootstrap_mean_ci, max_drawdown_pct, t_stat, wilson_interval
from sauh.orders import entry_order, plan_entry, protective_orders, reconcile
from sauh.strategies import donchian_breakout, param_grid
from sauh.walkforward import make_folds, walk_forward

from .helpers import make_bars


def test_wilson_matches_analytics_table():
    lo, hi = wilson_interval(60, 100)
    assert lo == pytest.approx(0.502, abs=0.002) and hi == pytest.approx(0.691, abs=0.002)
    assert wilson_interval(0, 0) == (0.0, 1.0)
    lo, hi = wilson_interval(30, 50)
    assert lo == pytest.approx(0.462, abs=0.002) and hi == pytest.approx(0.724, abs=0.002)


def test_bootstrap_deterministic_and_brackets_mean():
    x = np.array([1.0, -1, 2, -0.5, 1.5, -1, 0.5, 2, -1, 1])
    a, b = bootstrap_mean_ci(x), bootstrap_mean_ci(x)
    assert a == b and a[0] < x.mean() < a[1]


def test_drawdown_and_tstat():
    assert max_drawdown_pct(np.array([100, 120, 90, 110.0])) == pytest.approx(25.0)
    assert t_stat(np.array([1.0])) == 0.0 and t_stat(np.array([1.0, 1.0])) == 0.0
    assert t_stat(np.array([1.0, 2.0, 3.0])) == pytest.approx(3.4641, abs=1e-3)


def test_folds_are_disjoint_and_embargoed():
    folds = make_folds(1000, train=300, test=100, embargo=5)
    assert folds and all(f.test[0] - f.train[1] == 5 for f in folds)
    tests = [f.test for f in folds]
    for a, b in zip(tests, tests[1:], strict=False):
        assert a[1] <= b[0]
    assert folds[-1].test[1] <= 1000
    with pytest.raises(ValueError):
        make_folds(100, 0, 10)


def test_walk_forward_selects_on_train_only():
    rng = np.random.default_rng(5)
    n = 900
    c = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n)))
    bars = make_bars(list(zip(c, c * 1.004, c * 0.996, c, strict=True)))
    grid = list(param_grid({"entry_n": [10, 20], "atr_mult": [1.5, 3.0]}))
    folds = make_folds(n, 400, 150, embargo=3)
    out = walk_forward(
        bars, lambda b, p: donchian_breakout(b, **p), grid, BtConfig(), folds, min_trades=3
    )
    assert len(out) == len(folds)
    for fr in out:
        assert fr.params is None or fr.params in grid
        assert all(
            fr.fold.test[0] <= t.entry_i + fr.fold.test[0] < fr.fold.test[1] for t in fr.test_trades
        )


def test_param_grid_product():
    assert len(list(param_grid({"a": [1, 2], "b": [3, 4, 5]}))) == 6


TOML = """
[run]
mode = "paper"
coins = ["BTC", "SOL"]
[risk]
risk_pct = 1.0
max_leverage = 3
[limits]
daily_loss_pct = 3
max_drawdown_pct = 15
"""


def test_config_ok_and_defaults_safe():
    c = parse_config(TOML)
    assert c.mode == "paper" and c.coins == ("BTC", "SOL") and not c.confirm_live
    assert not live_allowed(c, {"SAUH_LIVE": "1"})


@pytest.mark.parametrize(
    "bad",
    [
        'mode = "yolo"',
        "risk_pct = 10",
        "max_leverage = 20",
        'coins = ["DOGE"]',
        "typo_key = 1",
        "daily_loss_pct = 20",
    ],
)
def test_config_rejects(bad):
    with pytest.raises(ConfigError):
        parse_config("[run]\n" + bad)


def test_config_bad_toml():
    with pytest.raises(ConfigError):
        parse_config("[run\n")


def test_live_needs_both_keys():
    c = parse_config('[run]\nmode = "live"\nconfirm_live = true')
    assert live_allowed(c, {"SAUH_LIVE": "1"})
    assert not live_allowed(c, {})
    assert not live_allowed(parse_config('[run]\nmode = "live"'), {"SAUH_LIVE": "1"})


def test_order_plan_long_and_protective():
    p = plan_entry("SOL", "long", 1.23456, 100.0, 95.0, 2, slippage_bps=10, take_profit_px=110.0)
    assert p.size == 1.23 and p.entry_limit_px == 100.1 and p.stop_trigger_px == 95.0
    e = entry_order(p)
    assert e["is_buy"] and e["order_type"] == {"limit": {"tif": "Ioc"}} and not e["reduce_only"]
    sl, tp = protective_orders(p, 1.2)
    assert sl["reduce_only"] and not sl["is_buy"] and sl["sz"] == 1.2
    assert sl["order_type"]["trigger"] == {"triggerPx": 95.0, "isMarket": True, "tpsl": "sl"}
    assert tp["order_type"]["trigger"]["tpsl"] == "tp" and tp["limit_px"] == 110.0
    assert sl["limit_px"] < sl["order_type"]["trigger"]["triggerPx"]  # worst acceptable fill below


def test_order_plan_short_and_guards():
    p = plan_entry("BTC", "short", 0.01, 100000.0, 101000.0, 5)
    assert not p.is_buy and p.stop_limit_px > p.stop_trigger_px
    assert protective_orders(p, 0.0) == []
    with pytest.raises(ValueError):
        plan_entry("BTC", "long", 1, 100, 105, 3)  # stop above a long entry
    with pytest.raises(ValueError):
        plan_entry("BTC", "short", 1, 100, 95, 3)
    with pytest.raises(ValueError):
        plan_entry("BTC", "sideways", 1, 100, 95, 3)


def test_reconcile_cases():
    acts = reconcile({"BTC": 0.1, "ETH": -1.0, "SOL": 2.0}, {"ETH": 1.0, "SOL": 1.5, "HYPE": 3.0})
    kinds = {a["coin"]: a["kind"] for a in acts}
    assert kinds == {
        "BTC": "local_only",
        "ETH": "side_flip",
        "SOL": "size_mismatch",
        "HYPE": "exchange_only",
    }
    assert reconcile({"BTC": 0.1}, {"BTC": 0.1}) == []


def test_example_config_parses_and_is_safe():
    from pathlib import Path

    text = (Path(__file__).parent.parent / "config" / "sauh.example.toml").read_text()
    c = parse_config(text)
    assert c.mode == "paper" and not c.confirm_live and c.risk_pct <= 2
