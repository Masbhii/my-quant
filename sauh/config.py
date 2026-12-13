"""TOML configuration with strict validation and a two-key live-trading gate."""

from __future__ import annotations

import math
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import Any

MODES = ("backtest", "paper", "testnet", "live")
ALLOWED_COINS = ("BTC", "ETH", "SOL", "HYPE")
SECTIONS = ("run", "risk", "limits")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    mode: str = "paper"
    coins: tuple[str, ...] = ("BTC", "ETH", "SOL", "HYPE")
    interval: str = "1h"
    equity0: float = 200.0
    risk_pct: float = 1.0
    max_leverage: float = 3.0
    max_open_positions: int = 2
    daily_loss_pct: float = 3.0
    max_drawdown_pct: float = 15.0
    confirm_live: bool = False


def parse_config(text: str) -> Config:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML: {exc}") from exc
    unknown_sections = set(raw) - set(SECTIONS)
    if unknown_sections:
        raise ConfigError(f"unknown tables or top-level keys: {sorted(unknown_sections)}")
    flat: dict[str, Any] = {}
    for section in SECTIONS:
        table = raw.get(section, {})
        if not isinstance(table, dict):
            raise ConfigError(f"[{section}] must be a table")
        for key, value in table.items():
            if key in flat:
                raise ConfigError(f"key {key!r} appears in more than one table")
            flat[key] = value
    known = set(Config.__dataclass_fields__)
    unknown = set(flat) - known
    if unknown:
        raise ConfigError(f"unknown keys: {sorted(unknown)}")
    cfg = Config(**{k: _check_type(k, v) for k, v in flat.items()})
    validate(cfg)
    return cfg


def _check_type(key: str, value: Any) -> Any:
    """Reject wrong types instead of coercing. The only widening allowed is int -> float."""
    default = {f.name: f.default for f in fields(Config)}[key]
    if isinstance(default, bool):
        if not isinstance(value, bool):
            raise ConfigError(f"{key} must be true or false (unquoted), got {value!r}")
        return value
    if isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{key} must be an integer, got {value!r}")
        return value
    if isinstance(default, float):
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ConfigError(f"{key} must be a number, got {value!r}")
        if not math.isfinite(value):
            raise ConfigError(f"{key} must be finite, got {value!r}")
        return float(value)
    if isinstance(default, str):
        if not isinstance(value, str):
            raise ConfigError(f"{key} must be a string, got {value!r}")
        return value
    if isinstance(default, tuple):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{key} must be a list of strings, got {value!r}")
        return tuple(value)
    raise ConfigError(f"no type rule for {key}")


def validate(cfg: Config) -> None:
    if cfg.mode not in MODES:
        raise ConfigError(f"mode must be one of {MODES}")
    bad = [c for c in cfg.coins if c not in ALLOWED_COINS]
    if not cfg.coins or bad:
        raise ConfigError(f"coins must be a non-empty subset of {ALLOWED_COINS}; got {bad}")
    if not 0 < cfg.risk_pct <= 2.0:
        raise ConfigError("risk_pct must be in (0, 2]")
    if not 0 < cfg.max_leverage <= 5.0:
        raise ConfigError("max_leverage must be in (0, 5] for this project")
    if cfg.equity0 <= 0:
        raise ConfigError("equity0 must be positive")
    if cfg.max_open_positions < 1:
        raise ConfigError("max_open_positions must be >= 1")
    if not 0 < cfg.daily_loss_pct < cfg.max_drawdown_pct <= 50:
        raise ConfigError("need 0 < daily_loss_pct < max_drawdown_pct <= 50")


def live_allowed(cfg: Config, env: Mapping[str, str]) -> bool:
    """Real-money orders need BOTH the config flag and the environment flag."""
    return cfg.mode == "live" and cfg.confirm_live and env.get("SAUH_LIVE") == "1"
