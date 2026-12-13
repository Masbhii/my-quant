import numpy as np
import pytest

from sauh.indicators import atr, donchian_high, donchian_low, ema, rsi, true_range


def test_ema_known_values():
    e = ema(np.array([1, 2, 3, 4, 5.0]), 3)
    assert np.isnan(e[:2]).all()
    assert e[2] == 2.0 and e[3] == pytest.approx(3.0) and e[4] == pytest.approx(4.0)


def test_true_range_uses_previous_close():
    tr = true_range(np.array([10, 12.0]), np.array([9, 11.5]), np.array([9.5, 12]))
    assert tr[0] == 1.0 and tr[1] == pytest.approx(2.5)  # |12 - 9.5|


def test_atr_constant_range():
    h = np.full(30, 11.0)
    l = np.full(30, 10.0)
    c = np.full(30, 10.5)
    a = atr(h, l, c, 14)
    assert np.isnan(a[12]) and a[13] == pytest.approx(1.0) and a[29] == pytest.approx(1.0)


def test_rsi_extremes():
    up = rsi(np.arange(1.0, 40), 14)
    assert up[-1] == 100.0
    down = rsi(np.arange(40.0, 1, -1), 14)
    assert down[-1] == pytest.approx(0.0)
    flat = rsi(np.full(40, 5.0), 14)
    assert flat[-1] == 50.0


def test_rsi_wilder_reference():
    # classic textbook series (Wilder) -> first RSI(14) about 70.46
    c = np.array(
        [
            44.34,
            44.09,
            44.15,
            43.61,
            44.33,
            44.83,
            45.10,
            45.42,
            45.84,
            46.08,
            45.89,
            46.03,
            45.61,
            46.28,
            46.28,
        ]
    )
    assert rsi(c, 14)[14] == pytest.approx(70.46, abs=0.05)


def test_donchian_excludes_current_bar():
    h = np.array([1, 2, 3, 10.0])
    assert donchian_high(h, 3)[3] == 3.0
    l = np.array([5, 4, 3, 0.0])
    assert donchian_low(l, 3)[3] == 3.0
    assert np.isnan(donchian_high(h, 3)[2])
