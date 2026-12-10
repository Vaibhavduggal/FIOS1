"""
Walk-forward backtest of FIOS signals on real NSE prices, with no look-ahead.

For each past trading day D:
  1. Replay every GDELT GKG 15-minute file from D-1 09:15 IST to D 09:15 IST
     (the same 24-hour window the live engine uses at the opening bell).
  2. Build events -> stock board -> Monte Carlo calls (1-day and 5-day), using only
     prices up to the close of D-1.
  3. Score the calls against what actually happened, relative to the Nifty 50:
       gap+day : close D-1 -> close D   (includes the opening gap)
       intraday: open D    -> close D   (what you can still capture after the open)
       5-day   : open D    -> close D+4

Google News RSS has no history, so this tests the GDELT half of FIOS (the main feed).

Usage: python scripts/backtest_gdelt.py [DAYS=20] [OUT_DIR=reports]
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import math
import sys
import time
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.signals import montecarlo  # noqa: E402
from app.signals.market import UA as MARKET_UA  # noqa: E402
from app.signals.engine import build_events, detect, expand_signals, stock_board  # noqa: E402
from app.signals.sources import parse_gkg_rows  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
GDELT = "https://data.gdeltproject.org/gdeltv2"
UA = {"User-Agent": MARKET_UA, "Accept": "application/json"}
csv.field_size_limit(10**8)


# ── prices ──
async def ohlc(client: httpx.AsyncClient, symbol: str, rng: str = "1y") -> dict[str, tuple[float, float]]:
    """date(IST) -> (open, close)"""
    for attempt in range(4):
        for host in ("query1", "query2"):
            try:
                r = await client.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}",
                                     params={"range": rng, "interval": "1d"})
                if r.status_code == 429:
                    continue
                r.raise_for_status()
                res = r.json()["chart"]["result"][0]
                q = res["indicators"]["quote"][0]
                out = {}
                for t, o, c in zip(res["timestamp"], q["open"], q["close"]):
                    if o and c:
                        out[datetime.fromtimestamp(t, IST).strftime("%Y-%m-%d")] = (float(o), float(c))
                return out
            except Exception:  # noqa: BLE001
                pass
        await asyncio.sleep(3 * (attempt + 1))
    return {}


# ── GDELT replay ──
async def slot_items(client: httpx.AsyncClient, stamp: str, sem: asyncio.Semaphore):
    async with sem:
        for attempt in range(3):
            try:
                r = await client.get(f"{GDELT}/{stamp}.gkg.csv.zip", timeout=60)
                if r.status_code == 404:
                    return stamp, []
                r.raise_for_status()
                break
            except Exception:  # noqa: BLE001
                await asyncio.sleep(2)
        else:
            return stamp, None
    z = zipfile.ZipFile(io.BytesIO(r.content))
    text = z.read(z.namelist()[0]).decode("utf-8", errors="replace")
    rows = list(csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE))
    items = [it for it in parse_gkg_rows(rows) if detect(it)]
    return stamp, items


def window_stamps(day: str) -> list[str]:
    open_ist = datetime.strptime(day + " 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    end = open_ist.astimezone(timezone.utc)
    start = end - timedelta(hours=24)
    out, t = [], start
    while t < end:
        out.append(t.strftime("%Y%m%d%H%M%S"))
        t += timedelta(minutes=15)
    return out


def stats(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    a = np.array(xs)
    sd = a.std(ddof=1) if len(a) > 1 else 0.0
    return {"n": len(a), "hit": round(float((a > 0).mean()), 3), "mean_pct": round(float(a.mean()) * 100, 3),
            "t": round(float(a.mean() / (sd / math.sqrt(len(a)))), 2) if sd > 0 else None}


async def main(n_days: int, out_dir: Path) -> None:
    t0 = time.time()
    async with httpx.AsyncClient(headers=UA, timeout=30, follow_redirects=True) as client:
        nifty = await ohlc(client, "^NSEI")
        days_all = sorted(nifty)
        today = datetime.now(IST).strftime("%Y-%m-%d")
        days_all = [d for d in days_all if d < today]
        test_days = days_all[-n_days:]
        print(f"testing {len(test_days)} trading days {test_days[0]} .. {test_days[-1]}")

        sem = asyncio.Semaphore(8)
        boards: dict[str, list[dict]] = {}
        for day in test_days:
            stamps = window_stamps(day)
            res = await asyncio.gather(*[slot_items(client, s, sem) for s in stamps])
            items = [it for _, its in res if its for it in its]
            missing = sum(1 for _, its in res if its is None)
            now = datetime.strptime(day + " 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST).astimezone(timezone.utc)
            events = build_events(items, now=now)
            for ev in events:
                expand_signals(ev, {}, {})
            boards[day] = stock_board(events, limit=400)
            print(f"  {day}: {len(items)} relevant articles, {len(events)} events, "
                  f"{len(boards[day])} stocks signalled{f', {missing} slots failed' if missing else ''}"
                  f"  [{time.time()-t0:.0f}s]")

        tickers = sorted({b["ticker"] for rows in boards.values() for b in rows if b["ticker"] in STOCK_BY_TICKER})
        print(f"fetching prices for {len(tickers)} stocks…")
        psem = asyncio.Semaphore(3)

        async def get(t):
            async with psem:
                return t, await ohlc(client, STOCK_BY_TICKER[t].yahoo)
        prices = dict(await asyncio.gather(*[get(t) for t in tickers]))

    # ── score ──
    idx = {d: i for i, d in enumerate(days_all)}
    rows_out = []
    for day, board in boards.items():
        i = idx[day]
        prev = days_all[i - 1]
        d5 = days_all[i + 4] if i + 4 < len(days_all) else None
        n_o, n_c = nifty[day]
        n_pc = nifty[prev][1]
        for b in board:
            p = prices.get(b["ticker"]) or {}
            if day not in p or prev not in p:
                continue
            o, c = p[day]
            pc = p[prev][1]
            hist_days = [d for d in days_all if d <= prev and d in p]
            px = np.array([p[d][1] for d in hist_days[-500:]])
            if len(px) < 120:
                continue
            row = {"day": day, "ticker": b["ticker"], "net": b["net"], "bias": b["bias"],
                   "conflicted": b["conflicted"], "driver": b["events"][0]["label"].split(":")[0],
                   "kind": b["events"][0]["kind"],
                   "ex_cc": (c / pc - 1) - (n_c / n_pc - 1), "ex_oc": (c / o - 1) - (n_c / n_o - 1)}
            if d5 and d5 in p:
                row["ex_5d"] = (p[d5][1] / o - 1) - (nifty[d5][1] / n_o - 1)
            for h in (1, 5):
                seed = int(hashlib.sha1(f"{day}{b['ticker']}{h}".encode()).hexdigest()[:8], 16)
                row[f"call_h{h}"] = montecarlo.evaluate(px, b, h, 3000, seed)["action"]
            rows_out.append(row)

    def signed(rows, key, dir_of):
        return [r[key] * dir_of(r) for r in rows if key in r and dir_of(r) != 0]

    bias_dir = lambda r: 1 if r["net"] > 0 else -1  # noqa: E731
    report = {"days": test_days, "rows": len(rows_out), "elapsed_s": round(time.time() - t0)}
    # 1) every board signal, by strength
    buckets = {"weak |net|<0.3": lambda r: abs(r["net"]) < 0.3, "medium 0.3-0.8": lambda r: 0.3 <= abs(r["net"]) < 0.8,
               "strong >=0.8": lambda r: abs(r["net"]) >= 0.8, "all": lambda r: True}
    report["by_strength"] = {name: {k: stats(signed([r for r in rows_out if f(r)], k, bias_dir))
                                    for k in ("ex_cc", "ex_oc", "ex_5d")} for name, f in buckets.items()}
    # 2) Monte Carlo calls
    calls = {}
    for h, key in ((1, "ex_cc"), (1, "ex_oc"), (5, "ex_5d")):
        for a in ("STRONG BUY", "BUY", "SELL", "STRONG SELL", "HOLD"):
            sel = [r for r in rows_out if r[f"call_h{h}"] == a]
            d = (lambda r: 1) if "BUY" in a else (lambda r: -1) if "SELL" in a else bias_dir
            calls[f"h{h} {a} [{key}]"] = stats(signed(sel, key, d))
    report["calls"] = calls
    # 3) by driver / kind
    by_drv = defaultdict(list)
    for r in rows_out:
        by_drv[r["driver"]].append(r)
    report["by_driver"] = {k: stats(signed(v, "ex_cc", bias_dir)) for k, v in
                           sorted(by_drv.items(), key=lambda kv: -len(kv[1]))}
    by_kind = defaultdict(list)
    for r in rows_out:
        by_kind[r["kind"]].append(r)
    report["by_kind"] = {k: stats(signed(v, "ex_cc", bias_dir)) for k, v in by_kind.items()}
    # 4) daily rank correlation (information coefficient)
    ics = []
    for day in test_days:
        rs = [r for r in rows_out if r["day"] == day]
        if len(rs) >= 8:
            a = np.argsort(np.argsort([r["net"] for r in rs]))
            b = np.argsort(np.argsort([r["ex_cc"] for r in rs]))
            ics.append(float(np.corrcoef(a, b)[0, 1]))
    report["ic"] = {"mean": round(float(np.mean(ics)), 3) if ics else None, "days": len(ics),
                    "t": round(float(np.mean(ics) / (np.std(ics, ddof=1) / math.sqrt(len(ics)))), 2) if len(ics) > 2 else None}

    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(IST).strftime("%Y%m%d")
    (out_dir / f"backtest_{stamp}.json").write_text(json.dumps(report, indent=1))
    with open(out_dir / f"backtest_{stamp}_rows.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=sorted({k for r in rows_out for k in r}))
        w.writeheader()
        w.writerows(rows_out)
    print(json.dumps({k: v for k, v in report.items() if k != "days"}, indent=1))


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 20,
                     Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "reports"))
