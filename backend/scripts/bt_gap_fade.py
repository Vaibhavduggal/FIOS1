"""Sell the big gap-up: at the open, short any FIOS stock that opened far above yesterday's close, buy back at 15:15.
Question from 15 Dec 2026 (India-US trade deal): textile and shrimp stocks opened +3-9% and faded all day.

Candidates, fixed before the run:
  G1  open >= +4% above the previous close, any FIOS stock (intraday-shortable)
  G2  open >= +3%
  G3  open >= +4% and FIOS read good news for the stock that day (net >= +0.3)
Trade exactly as the live shorts: sell in the pre-open auction (fill = open), SL-M stop at
open x (1 + max(2.5 sigma, 1%)) filled 0.1% beyond, else bought back at the close plus the 0.047% close-to-15:15
drift; NSE charges on a ~Rs 2,850 order (one slot of the live account). sigma = 20-day stdev of daily returns.
Bar on 2022-2024: at least 50 trades, average after charges > 0 with t >= 2, still > 0 with fills 0.1% worse.
Then run ONCE on 2025-2026: average after charges > 0, still > 0 with fills 0.1% worse.
Writes reports/bt_gap_fade.json.
"""
import csv
import json
import math
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts")); sys.path.insert(0, str(ROOT))
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
from app.signals import playbook  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

DEV, TEST = ("2022-01-01", "2024-12-31"), ("2025-01-01", "2026-12-31")
SLICE = 2850.0
CANDS = {"G1 gap >= 4%": (0.04, False), "G2 gap >= 3%": (0.03, False), "G3 gap >= 4% + good news": (0.04, True)}


def prices(t):
    px = {}
    for c in ("cache/bt2022", "cache"):
        f = ROOT / c / "prices" / f"{STOCK_BY_TICKER[t].yahoo}.json"
        if f.exists():
            px.update(json.loads(f.read_text()))
    return px


def good_news():
    out = {}
    for f in ("reports/bt_rows_2022.csv", "reports/bt_rows.csv"):
        for r in csv.DictReader(open(ROOT / f)):
            if r["variant"] == "base" and r["net"] not in ("", None):
                out[(r["day"], r["ticker"])] = float(r["net"])
    return out


def trades(gap_min, need_news, news, worse):
    out = []
    for t, s in STOCK_BY_TICKER.items():
        if t in L.NOT_INTRADAY:
            continue
        px = prices(t)
        ds = sorted(px)
        for i in range(21, len(ds)):
            d = ds[i]
            op, hi, lo, cl = px[d]
            pc = px[ds[i - 1]][3]
            if not (op and pc and cl) or op / pc - 1 < gap_min:
                continue
            if need_news and news.get((d, t), 0.0) < 0.3:
                continue
            rets = [math.log(px[ds[j]][3] / px[ds[j - 1]][3]) for j in range(i - 20, i) if px[ds[j - 1]][3] and px[ds[j]][3]]
            sig = st.pstdev(rets) if len(rets) > 5 else 0.02
            stop = op * (1 + max(2.5 * sig, 0.01))
            ex = stop * (1 + R.STOP_SLIP + worse) if hi >= stop else cl + (R.EXIT_1515 + worse) * op
            qty = max(1, int(SLICE // op))
            out.append((d, t, round(op / pc - 1, 4), ((op - ex) * qty - playbook.charges(qty * op)) / (qty * op) * 100, hi >= stop))
    return out


def stats(xs):
    p = [x[3] for x in xs]
    if len(p) < 2:
        return {"n": len(p)}
    m, sd = st.mean(p), st.stdev(p)
    return {"n": len(p), "avg_pct": round(m, 3), "t": round(m / (sd / math.sqrt(len(p))), 2), "win": round(sum(x > 0 for x in p) / len(p), 3),
            "stopped": round(sum(x[4] for x in xs) / len(xs), 3), "sum_pct": round(sum(p), 1)}


def main():
    news = good_news()
    out = {}
    for name, (g, nn) in CANDS.items():
        base, worse = trades(g, nn, news, 0.0), trades(g, nn, news, 0.001)
        r = {}
        for wn, (a, b) in (("dev", DEV), ("test", TEST)):
            r[wn] = stats([x for x in base if a <= x[0] <= b])
            r[wn + "_worse"] = stats([x for x in worse if a <= x[0] <= b])
        dv = r["dev"]
        r["passed_dev"] = bool(dv["n"] >= 50 and dv.get("avg_pct", 0) > 0 and dv.get("t", 0) >= 2 and r["dev_worse"].get("avg_pct", 0) > 0)
        r["passed_test"] = bool(r["passed_dev"] and r["test"].get("avg_pct", 0) > 0 and r["test_worse"].get("avg_pct", 0) > 0)
        r["by_year"] = {y: stats([x for x in base if x[0][:4] == y]) for y in sorted({x[0][:4] for x in base})}
        r["examples"] = sorted(base, key=lambda x: -x[2])[:5]
        out[name] = r
        print(name, "| dev", r["dev"], "| dev 0.1% worse", r["dev_worse"].get("avg_pct"), "| passed dev:", r["passed_dev"])
        print("   test", r["test"], "| test 0.1% worse", r["test_worse"].get("avg_pct"), "| passed test:", r["passed_test"])
        print("   by year", {y: (v["n"], v.get("avg_pct")) for y, v in r["by_year"].items()})
    (ROOT / "reports" / "bt_gap_fade.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
