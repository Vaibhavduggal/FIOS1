"""Full-feed strategy data (scripts/bt_fullfeed.py): global overnight cues (daily closes) and yearly fundamentals
for every stock in the universe, from Yahoo's public endpoints. Written to cache/fullfeed/."""
import asyncio
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

OUT = ROOT / "cache" / "fullfeed"
GLOBAL = {"spx": "^GSPC", "nasdaq": "^IXIC", "brent": "BZ=F", "gold": "GC=F", "usdinr": "USDINR=X", "dxy": "DX-Y.NYB",
          "us10y": "^TNX", "nikkei": "^N225", "hangseng": "^HSI", "usvix": "^VIX", "copper": "HG=F"}
FTYPES = "annualNetIncome,annualStockholdersEquity,annualOrdinarySharesNumber,annualTotalRevenue"
P1, P2 = 1577836800, 1797100000
HDR = {"User-Agent": "Mozilla/5.0"}


async def chart(c, sym):
    for host in ("query1", "query2"):
        try:
            r = await c.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}",
                            params={"period1": P1, "period2": P2, "interval": "1d"})
            res = r.json()["chart"]["result"][0]
            ts, q = res["timestamp"], res["indicators"]["quote"][0]
            from datetime import datetime, timezone
            out = {}
            for t, cl in zip(ts, q["close"]):
                if cl is not None:
                    out[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = cl
            return out
        except Exception as e:  # noqa: BLE001
            print("chart fail", sym, host, str(e)[:80], flush=True)
    return {}


async def fund(c, sym, sem):
    async with sem:
        for host in ("query1", "query2"):
            try:
                r = await c.get(f"https://{host}.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{sym}",
                                params={"symbol": sym, "type": FTYPES, "period1": P1, "period2": P2})
                out = {}
                for res in r.json()["timeseries"]["result"]:
                    t = res["meta"]["type"][0]
                    out[t] = {x["asOfDate"]: x["reportedValue"]["raw"] for x in (res.get(t) or []) if x}
                return out
            except Exception as e:  # noqa: BLE001
                print("fund fail", sym, host, str(e)[:80], flush=True)
        return {}


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=30, headers=HDR) as c:
        g = {k: await chart(c, s) for k, s in GLOBAL.items()}
        (OUT / "globals.json").write_text(json.dumps(g))
        print({k: (len(v), min(v) if v else None) for k, v in g.items()}, flush=True)
        sem = asyncio.Semaphore(4)
        tick = sorted(STOCK_BY_TICKER)
        res = await asyncio.gather(*[fund(c, STOCK_BY_TICKER[t].yahoo, sem) for t in tick])
        f = {t: r for t, r in zip(tick, res)}
        (OUT / "fund.json").write_text(json.dumps(f))
        have = sum(1 for r in f.values() if r.get("annualNetIncome"))
        print(f"fundamentals: {have}/{len(f)} stocks with yearly profit", flush=True)


asyncio.run(main())
