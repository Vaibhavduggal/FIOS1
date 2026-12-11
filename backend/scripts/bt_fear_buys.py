"""F3 in depth: on high-VIX days (when the SELL 1D rule sits out), buy FIOS's BUY 5D news calls in delivery.

Pre-registered (11 Dec 2026): Jev-soft rows, call_h5 BUY/STRONG BUY, VIX pct > 0.66, top 5 by news velocity,
buy at the open, sell at the close of the 5th session, next entry only after the exit (no overlapping money:
₹15k split equally, no leverage). Exact delivery charges per stock (0.03%/₹20 brokerage, STT 0.1% both sides,
stamp 0.015%, DP ₹15.93 per scrip sold). Selection test: replace each pick with a random stock from that
day's FIOS universe (any call), 2,000 runs. Informational: top 1 / top 2 (fewer DP charges), and calm days.

    python scripts/bt_fear_buys.py -> reports/bt_fear_buys.json
"""
from __future__ import annotations

import csv
import json
import random
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bt_fear_regime import charges, maxdd, tstat  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CAP = 15000.0


def main():
    rows = [r for r in csv.DictReader(open(ROOT / "reports" / "bt_rows.csv")) if r["variant"] == "jevsoft"
            and r["r_5d"] not in ("", None) and r["vix_pct"] not in ("", None)]
    days = sorted({r["day"] for r in rows})
    univ = defaultdict(list)
    buys = defaultdict(list)
    for r in rows:
        univ[r["day"]].append(float(r["r_5d"]))
        if r["call_h5"] in ("BUY", "STRONG BUY"):
            buys[r["day"]].append(r)
    vix = {r["day"]: float(r["vix_pct"]) for r in rows}

    def run(k, fear=True, rng=None):
        out, i = [], 0
        while i < len(days):
            d = days[i]
            ok = (vix[d] > 0.66) == fear and buys[d]
            if not ok:
                i += 1
                continue
            top = sorted(buys[d], key=lambda r: -float(r["velocity"] or 0))[:k]
            rets = [rng.choice(univ[d]) for _ in top] if rng else [float(r["r_5d"]) for r in top]
            per = CAP / len(top)
            cost = sum(charges(per, etf=False) for _ in top) / CAP
            out.append((d, st.mean(rets), cost, [r["ticker"] for r in top]))
            i += 5
        return out

    def summ(tr):
        net = [g - c for _, g, c, _ in tr]
        eq = [CAP]
        for x in net:
            eq.append(eq[-1] * (1 + x))
        h = len(net) // 2
        bym = defaultdict(float)
        for (d, *_), x in zip(tr, net):
            bym[d[:7]] += CAP * x
        return {"trades": len(tr), "gross_avg_pct": round(100 * st.mean(g for _, g, _, _ in tr), 3),
                "cost_avg_pct": round(100 * st.mean(c for _, _, c, _ in tr), 3),
                "net_avg_pct": round(100 * st.mean(net), 3), "t": round(tstat(net), 2),
                "win_rate": round(sum(x > 0 for x in net) / len(net), 2), "worst_pct": round(100 * min(net), 2),
                "halves_net_avg_pct": [round(100 * st.mean(net[:h]), 3), round(100 * st.mean(net[h:]), 3)],
                "final_rs": round(eq[-1]), "max_dd_pct": round(100 * maxdd(eq), 1),
                "rs_by_month_simple": {m: round(v) for m, v in sorted(bym.items())}}

    R = {}
    main_tr = run(5)
    R["F3_top5_fear"] = summ(main_tr)
    rng = random.Random(3)
    g0 = st.mean(g for _, g, _, _ in main_tr)
    null = [st.mean(g for _, g, _, _ in run(5, rng=rng)) for _ in range(2000)]
    R["F3_top5_fear"]["selection_p_vs_random_stocks"] = round((sum(x >= g0 for x in null) + 1) / 2001, 4)
    R["F3_top5_fear"]["random_stocks_gross_avg_pct"] = round(100 * st.mean(null), 3)
    R["F3_top5_fear"]["trades_list"] = [[d, round(100 * (g - c), 2), t] for d, g, c, t in main_tr]
    for k in (1, 2, 3):
        R[f"info_top{k}_fear"] = summ(run(k))
    R["info_top5_calm_days"] = summ(run(5, fear=False))
    (ROOT / "reports" / "bt_fear_buys.json").write_text(json.dumps(R, indent=1))
    for k, v in R.items():
        print(k, json.dumps({a: b for a, b in v.items() if a != "trades_list"}))


if __name__ == "__main__":
    main()
