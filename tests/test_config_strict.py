"""Regression tests for config type strictness (Rule 6: reject, do not coerce).

Found while porting Appendix B: ``parse_config`` checked key names but not value types, so a
quoted ``confirm_live = "false"`` was a truthy string and satisfied the live gate's config key.
Unknown top-level tables (for example a typo ``[rsik]``) were silently ignored.
"""

import pytest

from sauh.config import ConfigError, live_allowed, parse_config


@pytest.mark.parametrize(
    "text",
    [
        '[run]\nmode = "live"\nconfirm_live = "false"\n',  # string, truthy in Python
        '[run]\nmode = "live"\nconfirm_live = 1\n',  # int, truthy
        '[risk]\nrisk_pct = "1.0"\n',  # number as string
        "[risk]\nrisk_pct = true\n",  # bool is an int subclass
        "[limits]\nmax_open_positions = 1.5\n",  # float where int expected
        "[limits]\nmax_open_positions = true\n",
        "[run]\nmode = 1\n",
        '[run]\ncoins = "BTC"\n',  # string is iterable: would become ('B','T','C')
        "[run]\ncoins = [1, 2]\n",
        "[run]\ninterval = 60\n",
        "[run]\nequity0 = nan\n",
        "[run]\nequity0 = inf\n",
    ],
)
def test_wrong_types_rejected(text: str) -> None:
    with pytest.raises(ConfigError):
        parse_config(text)


def test_quoted_false_never_enables_live() -> None:
    text = '[run]\nmode = "live"\nconfirm_live = "false"\n'
    try:
        cfg = parse_config(text)
    except ConfigError:
        return
    assert not live_allowed(cfg, {"SAUH_LIVE": "1"})


@pytest.mark.parametrize(
    "text",
    [
        "[rsik]\nrisk_pct = 1.0\n",  # misspelled table
        'mode = "paper"\n',  # key outside any table
        "[run]\n[run.extra]\nx = 1\n",  # nested table
    ],
)
def test_unknown_tables_and_top_level_keys_rejected(text: str) -> None:
    with pytest.raises(ConfigError):
        parse_config(text)


def test_duplicate_key_across_tables_rejected() -> None:
    with pytest.raises(ConfigError):
        parse_config("[run]\nrisk_pct = 1.0\n[risk]\nrisk_pct = 1.5\n")


def test_int_accepted_for_float_fields() -> None:
    cfg = parse_config("[run]\nequity0 = 200\n[risk]\nrisk_pct = 1\nmax_leverage = 2\n")
    assert cfg.equity0 == 200.0 and isinstance(cfg.equity0, float)
    assert cfg.risk_pct == 1.0 and cfg.max_leverage == 2.0
