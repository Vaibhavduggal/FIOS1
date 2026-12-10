"""Rule search for the outright (unhedged) intraday short/long a small account actually trades.

The original rules were chosen on returns hedged against Nifty, which a ₹10-20k account can't do
cheaply (the ETF hedge doubles the charges). Here every candidate is scored on plain open->close
returns after a realistic cost (charges ~0.106% + exit slippage 0.03%, entry in the 09:00-09:08
pre-open auction at the official open). Chosen on the two train halves (robust = min t), then shown
once on the unseen last third. Writes rules.json calls[<type>]["plain"].
"""
from __future__ import annotations

import itertools
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from bt_analyze import load  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
COST = 0.00136  # 0.106% charges + 0.03% exit slippage; entry in the pre-open auction

GRID = {"k": [1, 2, 3, 4, 5], "min_net": [0.3, 0.5, 0.8],
        "trend": [None, 0.0, 0.01, 0.02],   # shorts: skip when Nifty's 5-day trend is above this (longs: below -x)
        "gap": [None, 0.5, 1.0],            # skip when the stock already gapped this many sigma our way
        "vix": [None, 0.8]}                 # skip when India VIX is above this percentile


def day_series(rows, side: int, p: dict) -> dict[str, float]:
    byd = defaultdict(list)
    for r in rows:
        if abs(r["net"]) < p["min_net"]:
            continue
        if p["trend"] is not None and r["nifty_tr5"] is not None and side * r["nifty_tr5"] < -p["trend"]:
            continue  # market running against us
        if p["gap"] is not None and r["gap_sig"] is not None and side * r["gap_sig"] > p["gap"]:
            continue  # move already happened at the open
        if p["vix"] is not None and r["vix_pct"] is not None and r["vix_pct"] > p["vix"]:
            continue
        byd[r["day"]].append(r)
    out = {}
    for d, lst in byd.items():
        lst = sorted(lst, key=lambda r: -(r["velocity"] or 0))[:p["k"]]
        out[d] = float(np.mean([side * r["r_oc"] - COST for r in lst]))
    return out


def stats(ser: dict[str, float], days_total: int) -> dict:
    x = np.array(list(ser.values()))
    if len(x) < 8:
        return {"days": len(x), "t": -9}
    t = float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x)))) if x.std(ddof=1) > 0 else 0
    eq = np.cumsum(x)
    dd = float(np.max(np.maximum.accumulate(eq) - eq))
    return {"days": len(x), "share_of_days": round(len(x) / days_total, 2), "avg_day_pct": round(x.mean() * 100, 3),
            "hit_days": round(float((x > 0).mean()), 3), "t": round(t, 2), "max_dd_pct": round(dd * 100, 2)}


def main() -> None:
    rows = [r for r in load(ROOT / "reports/bt_rows.csv") if r["variant"] == "jevsoft"]
    for r in rows:
        for f in ("velocity", "nifty_tr5"):
            v = r.get(f)
            r[f] = float(v) if v not in (None, "") else None
    days = sorted({r["day"] for r in rows})
    cut, mid = days[int(len(days) * 2 / 3)], days[int(len(days) / 3)]
    parts = {"train1": lambda d: d < mid, "train2": lambda d: mid <= d < cut, "test": lambda d: d >= cut}
    ndays = {k: sum(1 for d in days if f(d)) for k, f in parts.items()}
    cfg_path = ROOT / "app/signals/data/rules.json"
    cfg = json.loads(cfg_path.read_text())
    report = {}
    for side, ct in ((-1, "SELL 1D"), (1, "BUY 1D")):
        calls = ("SELL", "STRONG SELL") if side < 0 else ("BUY", "STRONG BUY")
        rs = [r for r in rows if r["call_h1"] in calls and r["r_oc"] is not None]
        res = []
        for vals in itertools.product(*GRID.values()):
            p = dict(zip(GRID, vals))
            ser = day_series(rs, side, p)
            sp = {k: stats({d: v for d, v in ser.items() if f(d)}, ndays[k]) for k, f in parts.items()}
            res.append({"rule": p, "robust_t": min(sp["train1"]["t"], sp["train2"]["t"]), **sp})
        res.sort(key=lambda x: -x["robust_t"])
        base = next(x for x in res if x["rule"] == {"k": 3, "min_net": 0.3, "trend": None, "gap": None, "vix": None})
        best = res[0]
        report[ct] = {"chosen": best, "current_rule_plain": base, "top5": res[:5], "candidates": len(res)}
        print(ct, "chosen", best["rule"], "robust train t", best["robust_t"], "TEST", best["test"])
        print(ct, "current", base["rule"], "TEST", base["test"])
        if ct in cfg["calls"]:
            cfg["calls"][ct]["plain"] = {"rule": best["rule"], "cost_pct": COST * 100, "train1": best["train1"],
                                         "train2": best["train2"], "test": best["test"],
                                         "proven": best["robust_t"] >= 2 and best["test"].get("t", 0) >= 1.5 and best["test"].get("avg_day_pct", 0) > 0}
    (ROOT / "reports/bt_plain.json").write_text(json.dumps(report, indent=1))
    cfg_path.write_text(json.dumps(cfg, indent=1))


if __name__ == "__main__":
    main()
