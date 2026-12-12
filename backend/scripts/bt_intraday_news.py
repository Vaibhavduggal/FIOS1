"""
Does news that breaks DURING market hours still pay after FIOS sees it? (signal study, no Jev)

For each trading day D (hourly bars from Jan 2024) and each decision hour H in 10:15 .. 14:15 IST, FIOS's live
news engine (build_events -> stock_board, the 'base' variant) is run on the GDELT items published before
H - 15 min (GDELT's update lag), over the 24 h before. A stock's FRESH news = the summed board score of its events
first seen in the last hour. Entry: the open of the hourly bar starting at H; exit: the close of the 15:15 bar.
Result per signal = direction x stock return (raw and minus Nifty over the same window); also the move in the
news direction from the previous close up to H (has the market already reacted?).

Usage: python scripts/bt_intraday_news.py [first_month last_month]   -> reports/bt_intraday_news_<first>_<last>.json
"""

from __future__ import annotations

import gzip
import json
import math
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.signals.engine import build_events, expand_signals, stock_board  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402
from scripts.bt_collect import IST, item_from  # noqa: E402

DIRS = [ROOT / "cache" / "bt2022" / "gdelt_days", ROOT / "cache" / "gdelt_days"]
H60 = ROOT / "cache" / "qlib" / "h60"
HOURS = ["10:15", "11:15", "12:15", "13:15", "14:15"]
_items: dict = {}
_h: dict = {}


def day_items(day):
    if day not in _items:
        for d in DIRS:
            p = d / f"{day}.json.gz"
            if p.exists():
                _items[day] = [item_from(x) for x in json.loads(gzip.decompress(p.read_bytes()))["items"]]
                break
        else:
            _items[day] = None
    return _items[day]


def hbars(sym):
    if sym not in _h:
        f = H60 / f"{sym.replace('^', '_')}.json"
        _h[sym] = {d: {b[0]: b for b in v} for d, v in json.loads(f.read_text()).items()} if f.exists() else {}
    return _h[sym]


def main(first="2024-01", last="2025-06"):
    t0 = time.time()
    nifty = hbars("^NSEI")
    days = sorted(d for d in nifty if first <= d[:7] <= last and "15:15" in nifty[d] and "09:15" in nifty[d])
    sig = []
    for k, D in enumerate(days):
        nxt = days[k + 1] if k + 1 < len(days) else None
        a, b = day_items(D), day_items(nxt) if nxt else None   # file D: D-1 09:15 -> D 09:15; file D+1: D 09:15 -> ...
        if a is None or b is None:
            continue
        pool = a + b
        prevc = {}
        for H in HOURS:
            now = datetime.strptime(f"{D} {H}", "%Y-%m-%d %H:%M").replace(tzinfo=IST).astimezone(timezone.utc)
            cut = now - timedelta(minutes=15)
            items = [it for it in pool if it.published and cut - timedelta(hours=24) <= it.published < cut]
            events = build_events(items, now=now)
            for ev in events:
                expand_signals(ev, {}, {})
            fresh_ids = {e.id for e in events if e.first_seen and e.first_seen >= now - timedelta(minutes=75)}
            if not fresh_ids:
                continue
            for bd in stock_board(events, limit=400):
                fresh = sum(e["direction"] * e["score"] for e in bd["events"] if e["event_id"] in fresh_ids)
                if abs(fresh) < 0.15:
                    continue
                st = STOCK_BY_TICKER.get(bd["ticker"])
                if not st:
                    continue
                hb = hbars(st.yahoo).get(D)
                if not hb or H not in hb or "15:15" not in hb or "09:15" not in hb:
                    continue
                pd_ = [x for x in sorted(hbars(st.yahoo)) if x < D]
                if not pd_ or "15:15" not in hbars(st.yahoo)[pd_[-1]]:
                    continue
                pc = hbars(st.yahoo)[pd_[-1]]["15:15"][4]
                en, ex = hb[H][1], hb["15:15"][4]
                ne, nx = nifty[D][H][1], nifty[D]["15:15"][4]
                s = 1 if fresh > 0 else -1
                sig.append({"d": D, "H": H, "t": bd["ticker"], "fresh": round(fresh, 3), "net": round(bd["net"], 3),
                            "r": s * (ex / en - 1), "x": s * ((ex / en - 1) - (nx / ne - 1)), "pre": s * (en / pc - 1)})
        if k % 20 == 0:
            print(f"  {D} [{k+1}/{len(days)}] signals {len(sig)} [{time.time()-t0:.0f}s]", flush=True)

    def summ(rows):
        if len(rows) < 10:
            return {"n": len(rows)}
        r = np.array([x["r"] for x in rows]); xx = np.array([x["x"] for x in rows]); p = np.array([x["pre"] for x in rows])
        by_day = defaultdict(list)
        for x in rows:
            by_day[x["d"]].append(x["x"])
        dm = np.array([np.mean(v) for v in by_day.values()])
        return {"n": len(rows), "days": len(dm), "avg_raw_pct": round(100 * r.mean(), 3), "avg_vs_nifty_pct": round(100 * xx.mean(), 3),
                "t_by_day": round(float(dm.mean() / (dm.std(ddof=1) / math.sqrt(len(dm)))), 2) if len(dm) > 2 else None,
                "win": round(float((r > 0).mean()), 3), "pre_move_pct": round(100 * p.mean(), 3)}

    out = {"all": summ(sig)}
    for th in (0.15, 0.3, 0.5, 1.0):
        for side, f in (("down (short)", lambda v: v < 0), ("up (long)", lambda v: v > 0)):
            out[f"|fresh|>={th} {side}"] = summ([x for x in sig if abs(x["fresh"]) >= th and f(x["fresh"])])
    for H in HOURS:
        out[f"hour {H}"] = summ([x for x in sig if x["H"] == H])
    out["fresh agrees with whole board"] = summ([x for x in sig if x["fresh"] * x["net"] > 0])
    out["not yet moved (pre against or flat)"] = summ([x for x in sig if x["pre"] <= 0])
    out["already moved our way"] = summ([x for x in sig if x["pre"] > 0])
    for k, v in out.items():
        print(f"{k:42s} {v}", flush=True)
    (ROOT / "reports" / f"bt_intraday_news_{first}_{last}.json").write_text(json.dumps({"summary": out, "signals": sig}))


if __name__ == "__main__":
    main(*sys.argv[1:3]) if len(sys.argv) >= 3 else main()
