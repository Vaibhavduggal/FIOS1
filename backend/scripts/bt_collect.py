"""
Phase 1 of the long backtest: download GDELT GKG history and keep only market-relevant items.

For every trading day D in the period it replays the 24 hours of 15-minute GKG files before
D 09:15 IST (the window the live engine sees at the opening bell), keeps the items FIOS's
detectors fire on, and saves them to cache/gdelt_days/D.json.gz. Resumable: finished days
are skipped. Prices are cached to cache/prices/*.json.

Usage: python scripts/bt_collect.py [DAYS=250]
Another period, kept apart from the main cache (env): FIOS_BT_CACHE=cache/bt2022 FIOS_BT_FROM=2022-01-03
FIOS_BT_TO=2025-11-28 python scripts/bt_collect.py 9999
"""

from __future__ import annotations

import asyncio
import csv
import gzip
import io
import json
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import os

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.signals.drivers import DRIVERS  # noqa: E402
from app.signals.market import UA as MARKET_UA  # noqa: E402
from app.signals.sources import Item  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
GDELT = "https://data.gdeltproject.org/gdeltv2"
HEADERS = {"User-Agent": MARKET_UA, "Accept": "application/json"}
CACHE = ROOT / os.getenv("FIOS_BT_CACHE", "cache")
BT_FROM, BT_TO = os.getenv("FIOS_BT_FROM"), os.getenv("FIOS_BT_TO")
DAYS_DIR = CACHE / "gdelt_days"
PRICE_DIR = CACHE / "prices"
KEEP_THEMES = {t for d in DRIVERS for t in d.gdelt_themes}


def _parse(blob: bytes) -> list[dict]:
    """Worker process: unzip + parse + detect one GKG file."""
    from app.signals.engine import detect
    from app.signals.sources import parse_gkg_rows

    csv.field_size_limit(10**8)
    z = zipfile.ZipFile(io.BytesIO(blob))
    text = z.read(z.namelist()[0]).decode("utf-8", errors="replace")
    rows = list(csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE))
    out = []
    for it in parse_gkg_rows(rows):
        if detect(it):
            d = asdict(it)
            d["published"] = it.published.isoformat()
            d["themes"] = [t for t in it.themes if t in KEEP_THEMES]
            d["extra"] = {}
            out.append(d)
    return out


def item_from(d: dict) -> Item:
    d = dict(d)
    d["published"] = datetime.fromisoformat(d["published"])
    return Item(**d)


def load_day(day: str) -> list[Item] | None:
    p = DAYS_DIR / f"{day}.json.gz"
    if not p.exists():
        return None
    return [item_from(d) for d in json.loads(gzip.decompress(p.read_bytes()))["items"]]


def window_stamps(day: str) -> list[str]:
    end = datetime.strptime(day + " 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST).astimezone(timezone.utc)
    t, out = end - timedelta(hours=24), []
    while t < end:
        out.append(t.strftime("%Y%m%d%H%M%S"))
        t += timedelta(minutes=15)
    return out


async def fetch(client: httpx.AsyncClient, stamp: str, sem: asyncio.Semaphore) -> bytes | None:
    async with sem:
        for attempt in range(4):
            try:
                r = await client.get(f"{GDELT}/{stamp}.gkg.csv.zip", timeout=90)
                if r.status_code == 404:
                    return b""
                r.raise_for_status()
                return r.content
            except Exception:  # noqa: BLE001
                await asyncio.sleep(2 * (attempt + 1))
    return None


async def ohlc(client: httpx.AsyncClient, symbol: str, rng: str = "2y") -> dict[str, list[float]]:
    """date(IST) -> [open, high, low, close], cached on disk for the day."""
    PRICE_DIR.mkdir(parents=True, exist_ok=True)
    f = PRICE_DIR / f"{symbol.replace('^', '_').replace('/', '_')}.json"
    if f.exists() and (BT_FROM or time.time() - f.stat().st_mtime < 20 * 3600):
        return json.loads(f.read_text())
    for attempt in range(5):
        for host in ("query1", "query2"):
            try:
                params = {"range": rng, "interval": "1d"}
                if BT_FROM:  # an older period: a year of history before it for volatility and VIX percentiles
                    a = datetime.fromisoformat(BT_FROM) - timedelta(days=400)
                    b = datetime.fromisoformat(BT_TO or "2100-01-01") + timedelta(days=15)
                    params = {"period1": int(a.replace(tzinfo=timezone.utc).timestamp()),
                              "period2": int(b.replace(tzinfo=timezone.utc).timestamp()), "interval": "1d"}
                r = await client.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}", params=params)
                if r.status_code == 429:
                    continue
                r.raise_for_status()
                res = r.json()["chart"]["result"][0]
                q = res["indicators"]["quote"][0]
                out = {}
                for t, o, h, lo, c in zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"]):
                    if o and c and h and lo:
                        out[datetime.fromtimestamp(t, IST).strftime("%Y-%m-%d")] = [o, h, lo, c]
                f.write_text(json.dumps(out))
                return out
            except Exception:  # noqa: BLE001
                pass
        await asyncio.sleep(3 * (attempt + 1))
    return {}


def trading_days(nifty: dict, n: int) -> list[str]:
    today = datetime.now(IST).strftime("%Y-%m-%d")
    ds = [d for d in sorted(nifty) if d < today]
    if BT_FROM:
        ds = [d for d in ds if BT_FROM <= d <= (BT_TO or today)]
    return ds[-n:]


async def main(n_days: int) -> None:
    DAYS_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    pool = ProcessPoolExecutor(4)
    loop = asyncio.get_running_loop()
    async with httpx.AsyncClient(headers=HEADERS, timeout=60, follow_redirects=True,
                                 limits=httpx.Limits(max_connections=32)) as client:
        nifty = await ohlc(client, "^NSEI")
        days = trading_days(nifty, n_days)
        todo = [d for d in days if not (DAYS_DIR / f"{d}.json.gz").exists()]
        print(f"{len(days)} trading days {days[0]}..{days[-1]}, {len(todo)} to collect", flush=True)
        sem = asyncio.Semaphore(16)

        async def one(stamp: str):
            blob = await fetch(client, stamp, sem)
            if not blob:
                return stamp, (None if blob is None else [])
            try:
                return stamp, await asyncio.wait_for(loop.run_in_executor(pool, _parse, blob), 90)
            except Exception:  # noqa: BLE001
                return stamp, None

        for k, day in enumerate(todo):
            res = await asyncio.gather(*[one(s) for s in window_stamps(day)])
            failed = [s for s, its in res if its is None]
            items = [it for _, its in res if its for it in its]
            payload = {"day": day, "slots": len(res), "failed": failed, "items": items}
            (DAYS_DIR / f"{day}.json.gz").write_bytes(gzip.compress(json.dumps(payload).encode()))
            el = time.time() - t0
            print(f"  [{k+1}/{len(todo)}] {day}: {len(items)} items, {len(failed)} failed slots "
                  f"[{el:.0f}s, eta {el/(k+1)*(len(todo)-k-1)/60:.0f}m]", flush=True)
    pool.shutdown()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 250))
