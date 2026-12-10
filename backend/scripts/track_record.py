"""Summarise a backtest rows CSV into the track record the dashboard shows.

Usage: python scripts/track_record.py reports/backtest_YYYYMMDD_rows.csv
Applies the live call rules' minimum-strength gate, scores each call type against the
Nifty-relative return, and writes app/signals/data/track_record.json.
"""
from __future__ import annotations

import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.signals.montecarlo import MIN_NET  # noqa: E402


def stat(x: list[float]) -> dict:
    a = np.array(x)
    if len(a) < 5:
        return {"n": int(len(a))}
    t = a.mean() / (a.std(ddof=1) / math.sqrt(len(a)))
    return {"n": int(len(a)), "hit": round(float((a > 0).mean()), 3), "avg_pct": round(float(a.mean()) * 100, 2),
            "t": round(float(t), 2)}


def main(path: str) -> None:
    rows = list(csv.DictReader(open(path)))
    for r in rows:
        for k in ("net", "ex_cc", "ex_oc", "ex_5d"):
            r[k] = float(r[k]) if r.get(k) not in (None, "") else None
    days = sorted({r["day"] for r in rows})
    out = {"period": [days[0], days[-1]], "trading_days": len(days), "stock_days": len(rows),
           "benchmark": "Nifty 50 (returns are relative to the index)", "min_net": MIN_NET, "calls": {}}
    for h, key, label in ((1, "ex_cc", "1D"), (5, "ex_5d", "5D")):
        for side in ("BUY", "SELL"):
            names = (side, f"STRONG {side}")
            d = 1 if side == "BUY" else -1
            sel = [r for r in rows if r[f"call_h{h}"] in names and abs(r["net"]) >= MIN_NET and r[key] is not None]
            halves = [[r[key] * d for r in sel if (r["day"] < days[len(days) // 2]) == first] for first in (True, False)]
            by_day = defaultdict(list)
            for r in sel:
                by_day[r["day"]].append(r[key] * d)
            s = stat([r[key] * d for r in sel])
            s["first_half"] = stat(halves[0])
            s["second_half"] = stat(halves[1])
            s["days_positive"] = round(float(np.mean([np.mean(v) > 0 for v in by_day.values()])), 3) if by_day else None
            h1, h2 = s["first_half"].get("hit", 0), s["second_half"].get("hit", 0)
            s["verdict"] = ("reliable" if s.get("hit", 0) >= 0.55 and min(h1, h2) >= 0.53 and (s.get("t") or 0) >= 2
                            else "unproven")
            out["calls"][f"{side} {label}"] = s
    weak = [r for r in rows if abs(r["net"]) < MIN_NET]
    out["weak_signals"] = stat([r["ex_cc"] * (1 if r["net"] > 0 else -1) for r in weak])
    dest = ROOT / "app" / "signals" / "data" / "track_record.json"
    dest.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
