import pytest

from sauh.rules import (
    floor_size,
    liquidation_price,
    maintenance_margin_rate,
    meets_min_notional,
    round_price,
)
from sauh.sizing import RiskGuard, RiskLimits, position_size


def test_round_price_sig_figs_and_decimals():
    assert round_price(1234.5678, 0) == 1234.6  # 5 sig figs
    assert round_price(0.0123456789, 0) == 0.012346  # 6 - 0 decimals max, 5 sig figs
    assert round_price(1.234567, 3) == 1.235  # max 3 decimals when szDecimals=3
    assert round_price(123456.7, 0) == 123457.0  # above 100k: integer


def test_round_price_rejects_bad():
    for bad in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            round_price(bad, 2)


def test_floor_size_never_rounds_up():
    assert floor_size(0.12399, 3) == 0.123
    assert floor_size(5.0, 3) == 5.0
    assert floor_size(0.0009, 3) == 0.0


def test_mmr_examples():
    assert maintenance_margin_rate(50) == pytest.approx(0.01)
    assert maintenance_margin_rate(20) == pytest.approx(0.025)
    assert maintenance_margin_rate(10) == pytest.approx(0.05)


def test_liquidation_numbers():
    mmr = 0.025
    assert liquidation_price(100, 1, 10, mmr) == pytest.approx(100 * 0.9 / 0.975)
    assert liquidation_price(100, -1, 10, mmr) == pytest.approx(100 * 1.1 / 1.025)
    assert liquidation_price(100, 1, 1, mmr) is None  # unleveraged long cannot be liquidated
    assert liquidation_price(100, -1, 1, mmr) == pytest.approx(200 / 1.025)


def test_liquidation_is_adverse_side():
    assert liquidation_price(100, 1, 5, 0.01) < 100
    assert liquidation_price(100, -1, 5, 0.01) > 100


def test_min_notional():
    assert meets_min_notional(0.1, 100)
    assert not meets_min_notional(0.09, 100)


def test_position_size_reference_case():
    r = position_size(1000, 1.0, 100, 98, 5, 3)
    assert r.ok and r.size == 5.0 and r.notional == 500.0 and r.risk_usd == 10.0


def test_position_size_short_symmetry():
    r = position_size(1000, 1.0, 100, 102, 5, 3)
    assert r.ok and r.size == 5.0


def test_position_size_leverage_cap():
    # tiny stop would imply huge size; cap = 2x equity
    r = position_size(1000, 1.0, 100, 99.99, 2, 3)
    assert r.ok and r.notional <= 2000.0 + 1e-6


def test_position_size_200_dollar_account():
    r = position_size(200, 1.0, 100, 98, 3, 3)  # $2 risk, 2% stop -> $100 notional
    assert r.ok and r.notional == pytest.approx(100.0) and r.leverage == pytest.approx(0.5)


def test_position_size_rejections():
    assert (
        position_size(200, 1.0, 100, 99.9, 3, 3, min_notional=1000).reason == "below_min_notional"
    )
    assert position_size(0, 1.0, 100, 98, 3, 3).reason == "no_equity"
    assert position_size(200, 1.0, 100, 100, 3, 3).reason == "bad_stop"
    assert position_size(200, 1.0, 100, -5, 3, 3).reason == "bad_stop"


def test_risk_guard_daily_and_positions():
    g = RiskGuard(RiskLimits(max_open_positions=1, daily_loss_pct=3, max_drawdown_pct=15), 1000)
    day = 86_400_000
    assert g.allow_entry(day, 1000, 0) == (True, "ok")
    assert g.allow_entry(day, 1000, 1) == (False, "max_positions")
    assert g.allow_entry(day + 10, 965, 0) == (False, "daily_loss_limit")
    assert g.allow_entry(2 * day, 965, 0) == (True, "ok")  # new day, new baseline


def test_risk_guard_kill_switch_is_sticky():
    g = RiskGuard(RiskLimits(max_drawdown_pct=15), 1000)
    g.on_equity(0, 840)
    assert g.killed
    g.on_equity(1, 2000)  # recovery does not clear it
    assert g.allow_entry(2, 2000, 0) == (False, "kill_switch")
