"""Structured JSON logging with secret redaction, plus optional Indonesian Telegram alerts.

Telegram is OFF by default (when `TELEGRAM_BOT_TOKEN` or `TELEGRAM_CHAT_ID` is unset).
Notification errors are caught and logged; they must never crash trading.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from typing import Any

# Masks raw 32-byte hex keys (optional 0x) and Telegram bot tokens (<digits>:<token>).
_HEX_KEY_RE = re.compile(r"(?<![0-9a-fA-F])(?:0x)?[0-9a-fA-F]{64}(?![0-9a-fA-F])")
_TG_TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}\b")


def redact_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    out = _HEX_KEY_RE.sub("[REDACTED_KEY]", text)
    out = _TG_TOKEN_RE.sub("[REDACTED_TOKEN]", out)
    for sec in extra_secrets:
        if sec and len(sec) >= 8:
            out = out.replace(sec, "[REDACTED]")
    return out


class SecretRedactionFilter(logging.Filter):
    """Masks any secret-looking string in log messages and args before emission."""

    def __init__(self, extra_secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._extra = tuple(s for s in extra_secrets if s and len(s) >= 8)

    def filter(self, record: logging.LogRecord) -> bool:
        rendered = record.getMessage()
        record.msg = redact_text(rendered, self._extra)
        record.args = ()
        return True


class JsonLogFormatter(logging.Formatter):
    """Formats every log record as a single-line redacted JSON object."""

    def __init__(self, extra_secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._extra = tuple(s for s in extra_secrets if s and len(s) >= 8)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts_ms": int(record.created * 1000),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact_text(record.getMessage(), self._extra),
        }
        if record.exc_info:
            payload["exc"] = redact_text(self.formatException(record.exc_info), self._extra)
        return json.dumps(payload, ensure_ascii=False)


def configure_json_logger(
    name: str = "sauh",
    *,
    level: int = logging.INFO,
    stream: Any = None,
    extra_secrets: Iterable[str] = (),
) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.handlers.clear()
    handler = logging.StreamHandler(stream)
    handler.addFilter(SecretRedactionFilter(extra_secrets))
    handler.setFormatter(JsonLogFormatter(extra_secrets))
    logger.addHandler(handler)
    logger.propagate = False
    return logger


TelegramTransport = Callable[[str, dict[str, Any]], Any]


def _urllib_tg_transport(url: str, payload: dict[str, Any]) -> Any:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10.0) as resp:  # noqa: S310
        return json.loads(resp.read())


class TelegramNotifier:
    """Optional Telegram alert sender. Off by default; never raises on failure."""

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        transport: TelegramTransport = _urllib_tg_transport,
        logger: logging.Logger | None = None,
    ) -> None:
        src = os.environ if env is None else env
        self._token = src.get("TELEGRAM_BOT_TOKEN", "").strip()
        self._chat_id = src.get("TELEGRAM_CHAT_ID", "").strip()
        self._transport = transport
        self._log = logger or logging.getLogger("sauh.notify")

    @property
    def enabled(self) -> bool:
        return bool(self._token and self._chat_id)

    def send(self, text: str) -> bool:
        if not self.enabled:
            return False
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload = {"chat_id": self._chat_id, "text": redact_text(text, (self._token,))}
        try:
            self._transport(url, payload)
            return True
        except Exception as exc:
            self._log.warning(
                "notifikasi telegram gagal: %s", redact_text(str(exc), (self._token,))
            )
            return False


# Indonesian alert message builders
def fmt_entry(coin: str, side: int, size: float, px: float, stop_px: float, mode: str) -> str:
    arah = "LONG" if side > 0 else "SHORT"
    return (
        f"[SAUH {mode.upper()}] MASUK {arah} {coin} | ukuran={size} | "
        f"harga={px:.4f} | stop={stop_px:.4f}"
    )


def fmt_exit(coin: str, side: int, r_mult: float, pnl_usd: float, reason: str, mode: str) -> str:
    arah = "LONG" if side > 0 else "SHORT"
    return (
        f"[SAUH {mode.upper()}] KELUAR {arah} {coin} ({reason}) | "
        f"R={r_mult:+.2f}R | PnL=${pnl_usd:+.2f}"
    )


def fmt_kill_switch(drawdown_pct: float, peak: float, equity: float, mode: str) -> str:
    return (
        f"[SAUH {mode.upper()}] KILL SWITCH AKTIF | drawdown={drawdown_pct:.1f}% "
        f"(puncak=${peak:.2f}, ekuitas=${equity:.2f}). Entri baru diblokir permanen."
    )


def fmt_stale_data(coin: str, code: str, detail: str, mode: str) -> str:
    return f"[SAUH {mode.upper()}] DATA BERMASALAH {coin} ({code}): {detail}. Trading ditahan."


def fmt_reconcile_mismatch(coin: str, kind: str, local: float, exchange: float, mode: str) -> str:
    return (
        f"[SAUH {mode.upper()}] REKONSILIASI TIDAK COCOK {coin} ({kind}): "
        f"lokal={local}, bursa={exchange}. Tidak ditutup otomatis; butuh tindakan operator."
    )


def fmt_heartbeat_stale(age_s: float, max_age_s: float) -> str:
    return (
        f"[SAUH] HEARTBEAT BASI: terakhir {age_s:.0f} detik lalu "
        f"(batas {max_age_s:.0f} detik, ts={int(time.time())}). Periksa proses daemon."
    )
