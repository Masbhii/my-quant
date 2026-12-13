"""TOML configuration with strict validation and a two-key live-trading gate."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass

MODES = ("backtest", "paper", "testnet", "live")
ALLOWED_COINS = ("BTC", "ETH", "SOL", "HYPE")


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
    flat: dict = {}
    for section in ("run", "risk", "limits"):
        flat.update(raw.get(section, {}))
    known = set(Config.__dataclass_fields__)
    unknown = set(flat) - known
    if unknown:
        raise ConfigError(f"unknown keys: {sorted(unknown)}")
    if "coins" in flat:
        flat["coins"] = tuple(flat["coins"])
    cfg = Config(**flat)
    validate(cfg)
    return cfg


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
