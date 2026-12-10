"""
Jev's final check on each backtest trade: given the stock, side, headlines and how the
price already reacted, the probability the trade works (beats the Nifty over its horizon).

Reads reports/bt_rows.csv (base variant, rows with a BUY/SELL call), caches answers in
cache/jev_trade.json keyed by day|ticker|horizon|side. Hard spending cap.

Look-ahead caution: Jev's training data may include parts of the backtest year, so judge this
filter on the months after its release (Nov 2026 on) and on the live forward test.

Usage: python scripts/bt_jev_trade.py [--budget-usd 0.6]
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.signals import jev  # noqa: E402

CACHE = ROOT / "cache" / "jev_trade.json"
PRICE_PER_M = 0.042


def tasks(rows):
    for r in rows:
        if r["variant"] != "base" or not r.get("headlines"):
            continue
        for h in (1, 5):
            call = r.get(f"call_h{h}", "HOLD")
            if call == "HOLD":
                continue
            side = 1 if "BUY" in call else -1
            key = f"{r['day']}|{r['ticker']}|{h}|{side}"
            row = {"name": r["name"], "ticker": r["ticker"], "sector": r["sector"], "side": side, "horizon": h,
                   "net": float(r["net"]), "driver": r["driver"], "pre_pct": float(r["pre_pct"]),
                   "pre_sig": float(r["pre_sig"]) , "gap_pct": float(r["gap_pct"]),
                   "vix_pct": float(r["vix_pct"]) if r.get("vix_pct") else 0.5}
            yield key, jev.trade_state(row, r["headlines"].split(" || ")), jev.trade_questions(side, h)


async def run(todo, cache, budget):
    os.environ.setdefault("TYPESAFE_API_KEY", "proxyinjected")
    url, key, model = jev._endpoint()
    spent, stop, t0 = 0, False, time.time()
    sem = asyncio.Semaphore(12)
    async with httpx.AsyncClient(timeout=30) as client:
        async def one(k, state, qs):
            nonlocal spent, stop
            if stop:
                return
            async with sem:
                for attempt in range(3):
                    try:
                        r = await client.post(url, json={"model": model, "state": state, "questions": qs},
                                              headers={"Authorization": f"Bearer {key}"})
                        if r.status_code == 429:
                            await asyncio.sleep(2 * (attempt + 1))
                            continue
                        r.raise_for_status()
                        js = r.json()
                        spent += js.get("usage", {}).get("input_tokens", 500)
                        cache[k] = jev.parse(js).get("works")
                        break
                    except Exception as e:  # noqa: BLE001
                        if attempt == 2:
                            print("fail:", str(e)[:120], flush=True)
                        await asyncio.sleep(1)
            if spent / 1e6 * PRICE_PER_M >= budget:
                stop = True
        for i in range(0, len(todo), 500):
            await asyncio.gather(*[one(*t) for t in todo[i:i + 500]])
            CACHE.write_text(json.dumps(cache))
            print(f"  {min(i+500, len(todo))}/{len(todo)}, {spent/1e6:.2f}M tokens = ${spent/1e6*PRICE_PER_M:.3f} "
                  f"[{time.time()-t0:.0f}s]", flush=True)
            if stop:
                print("budget cap reached", flush=True)
                break


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget-usd", type=float, default=0.6)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    csv.field_size_limit(10**8)
    rows = list(csv.DictReader(open(ROOT / "reports" / "bt_rows.csv")))
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    todo = [t for t in tasks(rows) if t[0] not in cache]
    print(f"{len(todo)} trades to judge, est. ${len(todo)*550/1e6*PRICE_PER_M:.3f} (cap ${a.budget_usd})", flush=True)
    if todo and not a.dry:
        asyncio.run(run(todo, cache, a.budget_usd))


if __name__ == "__main__":
    main()
