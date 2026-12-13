"""Capture raw responses from the public, read-only mainnet /info endpoint into tests/fixtures/.

No key, no address, no account data: only market-wide requests (meta, candles, funding, asset
contexts). Filenames carry the UTC capture date so a stale fixture is obvious.

Usage: python scripts/capture_fixtures.py [--coin BTC] [--out tests/fixtures]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sauh.hl_info import HOUR_MS, MAINNET_URL, urllib_transport  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", default="BTC")
    ap.add_argument("--out", default="tests/fixtures")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    post = urllib_transport(MAINNET_URL, timeout=30.0)
    now = int(time.time() * 1000)
    date = datetime.now(UTC).strftime("%Y-%m-%d")
    coin = args.coin

    requests = {
        "meta": {"type": "meta"},
        "metaAndAssetCtxs": {"type": "metaAndAssetCtxs"},
        f"candleSnapshot_{coin}_1h_50": {
            "type": "candleSnapshot",
            "req": {
                "coin": coin,
                "interval": "1h",
                "startTime": now - 50 * HOUR_MS,
                "endTime": now,
            },
        },
        f"fundingHistory_{coin}_200h": {
            "type": "fundingHistory",
            "coin": coin,
            "startTime": now - 200 * HOUR_MS,
            "endTime": now,
        },
    }
    for name, payload in requests.items():
        body = post(payload)
        path = out / f"{name}_{date}.json"
        record = {"captured_at_ms": now, "request": payload, "response": body}
        path.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
        size = len(body) if isinstance(body, list | dict) else "?"
        print(f"{path}  top-level={type(body).__name__} len={size}")
        time.sleep(0.5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
