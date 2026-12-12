"""Hourly NSE bars (Yahoo keeps ~730 days) for the universe and Nifty: cache/hourly/<symbol>.json
   {date: [[HH:MM, open, high, low, close], ...]} in IST. Used to test entering after the open (bt_after_open.py).

    python scripts/bt_hourly.py
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402
from scripts.bt_collect import IST  # noqa: E402

OUT = ROOT / "cache" / "hourly"


async def one(client, sem, symbol):
    f = OUT / f"{symbol.replace('^', '_')}.json"
    if f.exists():
        return True
    async with sem:
        for attempt in range(4):
            for host in ("query1", "query2"):
                try:
                    r = await client.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}",
                                         params={"range": "730d", "interval": "60m", "includePrePost": "false"})
                    if r.status_code == 429:
                        continue
                    r.raise_for_status()
                    res = r.json()["chart"]["result"][0]
                    q = res["indicators"]["quote"][0]
                    out: dict[str, list] = {}
                    for t, o, h, lo, c in zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"]):
                        if o and c and h and lo:
                            dt = datetime.fromtimestamp(t, IST)
                            out.setdefault(dt.strftime("%Y-%m-%d"), []).append([dt.strftime("%H:%M"), o, h, lo, c])
                    f.write_text(json.dumps(out))
                    return True
                except Exception:  # noqa: BLE001
                    pass
            await asyncio.sleep(3 * (attempt + 1))
    return False


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    syms = sorted({s.yahoo for s in STOCK_BY_TICKER.values()}) + ["^NSEI"]
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": "Mozilla/5.0"}) as client:
        ok = await asyncio.gather(*[one(client, sem, s) for s in syms])
    print(f"{sum(ok)}/{len(syms)} symbols")


if __name__ == "__main__":
    asyncio.run(main())
