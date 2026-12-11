"""If the trader is late, does the morning list still pay? Last ~60 sessions of 5-minute bars.

The day's morning SELL list (Jev-weighted news, |net| >= 0.3, top 5 by news velocity, as recorded before
the open in reports/bt_rows.csv) is entered at different times and held to 15:15. Shown for all days and
for calm days (VIX at or below the 66th percentile, Nifty gap <= +0.3%), after 0.16% costs (no auction).
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bt_intraday import bars  # noqa: E402
from bt_walkforward import prepare  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TIMES = ["09:15", "09:20", "09:30", "09:45", "10:00", "10:30", "11:00", "12:00", "13:00"]
COST_OPEN, COST_LATE = 0.00136, 0.0016


def main():
    by, days = prepare()
    out = {}
    cache = {}
    for calm in (False, True):
        res = {t: [] for t in TIMES}
        for d in days:
            lst = [r for r in by["jevsoft"].get(d, []) if abs(r["net"]) >= 0.3]
            if not lst:
                continue
            r0 = lst[0]
            if calm and ((r0["vix_pct"] or 0) > 0.66 or (r0["ngap"] or 0) > 0.003):
                continue
            lst = sorted(lst, key=lambda r: -(r["velocity"] or 0))[:5]
            day_rows = {t: [] for t in TIMES}
            for r in lst:
                sym = STOCK_BY_TICKER[r["ticker"]].yahoo
                if sym not in cache:
                    cache[sym] = bars(sym)
                bl = cache[sym].get(d)
                if not bl:
                    continue
                hm = [datetime.fromtimestamp(b[0], __import__("bt_collect").IST).strftime("%H:%M") for b in bl]
                close = [b[4] for b, h in zip(bl, hm) if h <= "15:10"]
                if not close:
                    continue
                for t in TIMES:
                    i = next((k for k, h in enumerate(hm) if h >= t), None)
                    if i is None:
                        continue
                    e = bl[i][1]
                    day_rows[t].append(-(close[-1] / e - 1) - (COST_OPEN if t == "09:15" else COST_LATE))
            for t in TIMES:
                if day_rows[t]:
                    res[t].append(float(np.mean(day_rows[t])))
        out["calm" if calm else "all"] = {}
        for t in TIMES:
            x = np.array(res[t])
            if len(x) > 2:
                out["calm" if calm else "all"][t] = {"days": len(x), "avg_day_pct": round(x.mean() * 100, 3),
                                                     "t": round(float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x)))), 2),
                                                     "days_pos": round(float((x > 0).mean()), 2)}
    print(json.dumps(out, indent=1))
    (ROOT / "reports/bt_late_entry.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
