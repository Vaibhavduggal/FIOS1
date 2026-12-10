"""
Phase 3: choose call rules on the first two thirds of the period (train) and report how
they did on the last third (test), which the selection never saw.

Each candidate rule set = news variant x minimum signal strength x filters:
  confirm k : skip if the stock already moved against the signal by > k daily sigmas
              between the news and the open (the market disagrees)
  gap k     : skip if the opening gap alone is > k sigmas against the signal
  stale x   : skip if more than x of the signal comes from stories that were already
              live the day before (old news, likely priced in)
  vix p     : skip when India VIX is above its p-th percentile of the past year
  trend     : only BUY when the Nifty's 5-day trend is up, only SELL when it is down

Returns are measured from the open of the signal day (the first price you can trade),
relative to the Nifty 50 and also raw, after an estimated round-trip cost.
Significance uses day-clustered t (each day's trades averaged first), because calls on the
same day share the same news and are not independent.

Usage: python scripts/bt_analyze.py [reports/bt_rows.csv]
"""

from __future__ import annotations

import csv
import itertools
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
COST = {1: 0.0010, 5: 0.0030}  # round trip: brokerage + STT + slippage (intraday / futures-swing)
OUTCOME = {1: "x_oc", 5: "x_5d"}
RAW = {1: "r_oc", 5: "r_5d"}


def load(path: Path) -> list[dict]:
    rows = list(csv.DictReader(open(path)))
    num = ("net", "conf", "pre_sig", "gap_sig", "stale", "vix_pct", "nifty_tr5", "x_oc", "x_5d", "r_oc", "r_5d",
           "x_cc", "pup_h1", "pup_h5", "edge_h1", "edge_h5", "lead_age_h", "sigma_d", "conflicted", "hi_oc", "lo_oc")
    for r in rows:
        for k in num:
            v = r.get(k)
            r[k] = float(v) if v not in (None, "") else None
    return rows


def score(trades: list[tuple[str, float]], cost: float) -> dict:
    """trades: (day, signed return). Stats after cost, with day-clustered t."""
    if len(trades) < 5:
        return {"n": len(trades)}
    a = np.array([x for _, x in trades]) - cost
    by_day = defaultdict(list)
    for (d, _), x in zip(trades, a):
        by_day[d].append(x)
    dm = np.array([np.mean(v) for v in by_day.values()])
    t_day = float(dm.mean() / (dm.std(ddof=1) / math.sqrt(len(dm)))) if len(dm) > 2 and dm.std(ddof=1) > 0 else 0.0
    return {"n": len(a), "days": len(dm), "hit": round(float((a > 0).mean()), 3),
            "avg_pct": round(float(a.mean() * 100), 3), "t_day": round(t_day, 2),
            "days_pos": round(float((dm > 0).mean()), 3)}


def passes(r: dict, rule: dict, side: int) -> bool:
    if abs(r["net"]) < rule["min_net"]:
        return False
    if rule["confirm"] is not None and r["pre_sig"] is not None and r["pre_sig"] < -rule["confirm"]:
        return False
    if rule["gap"] is not None and r["gap_sig"] is not None and r["gap_sig"] < -rule["gap"]:
        return False
    if rule["stale"] is not None and r["stale"] is not None and r["stale"] > rule["stale"]:
        return False
    if rule["vix"] is not None and r["vix_pct"] is not None and r["vix_pct"] > rule["vix"]:
        return False
    if rule["trend"] and r["nifty_tr5"] is not None and (r["nifty_tr5"] > 0) != (side > 0):
        return False
    return True


def trades_for(rows, rule, side, h, use_mc, key=None):
    key = key or OUTCOME[h]
    names = ("BUY", "STRONG BUY") if side > 0 else ("SELL", "STRONG SELL")
    out = []
    for r in rows:
        if r[key] is None:
            continue
        if use_mc:
            if r[f"call_h{h}"] not in names:
                continue
        elif (r["net"] > 0) != (side > 0):
            continue
        if passes(r, rule, side):
            out.append((r["day"], r[key] * side))
    return out


GRID = {
    "min_net": [0.3, 0.5, 0.8],
    "confirm": [None, 0.5, 1.0, 1.5],
    "gap": [None, 0.5, 1.0],
    "stale": [None, 0.5, 0.8],
    "vix": [None, 0.8],
    "trend": [False, True],
}
BASE_RULE = {"min_net": 0.3, "confirm": None, "gap": None, "stale": None, "vix": None, "trend": False}


def main(path: Path) -> None:
    rows = load(path)
    days = sorted({r["day"] for r in rows})
    cut = days[int(len(days) * 2 / 3)]
    variants = sorted({r["variant"] for r in rows})
    by_var = {v: [r for r in rows if r["variant"] == v] for v in variants}
    report = {"period": [days[0], days[-1]], "days": len(days), "train": [days[0], cut], "test": [cut, days[-1]],
              "variants": variants, "costs": COST, "results": {}}

    # 1) how the raw signal behaves (direction = sign of net), by strength, per variant
    raw = {}
    for v in variants:
        for lo, hi in ((0, 0.3), (0.3, 0.8), (0.8, 99)):
            sel = [r for r in by_var[v] if lo <= abs(r["net"]) < hi]
            for h in (1, 5):
                tr = [(r["day"], r[OUTCOME[h]] * (1 if r["net"] > 0 else -1)) for r in sel if r[OUTCOME[h]] is not None]
                for side, name in ((1, "bull"), (-1, "bear")):
                    trs = [(r["day"], r[OUTCOME[h]]) for r in sel if r[OUTCOME[h]] is not None and (r["net"] > 0) == (side > 0)]
                    raw[f"{v} |net| {lo}-{hi} {name} {h}D"] = score([(d, x * side) for d, x in trs], 0)
    report["raw_signal"] = raw

    # 2) rule search on train, evaluated on test
    keys = list(GRID)
    combos = [dict(zip(keys, vals)) for vals in itertools.product(*GRID.values())]
    for h in (1, 5):
        for side, sname in ((1, "BUY"), (-1, "SELL")):
            cands = []
            for v in variants:
                train = [r for r in by_var[v] if r["day"] < cut]
                for use_mc in (True, False):
                    for rule in combos:
                        s = score(trades_for(train, rule, side, h, use_mc), COST[h])
                        if s.get("n", 0) >= 60 and s.get("days", 0) >= 25:
                            cands.append((s["t_day"], v, use_mc, rule, s))
            cands.sort(key=lambda c: -c[0])
            res = {"tested_rule_sets": len(cands)}
            base_v = "base"
            for label, (v, use_mc, rule) in {"current_rules": (base_v, True, BASE_RULE)}.items():
                tr = [r for r in by_var[v] if r["day"] < cut]
                te = [r for r in by_var[v] if r["day"] >= cut]
                res[label] = {"train": score(trades_for(tr, rule, side, h, use_mc), COST[h]),
                              "test": score(trades_for(te, rule, side, h, use_mc), COST[h])}
            best = []
            for t, v, use_mc, rule, s in cands[:5]:
                te = [r for r in by_var[v] if r["day"] >= cut]
                best.append({"variant": v, "monte_carlo": use_mc, "rule": rule, "train": s,
                             "test": score(trades_for(te, rule, side, h, use_mc), COST[h]),
                             "test_raw": score(trades_for(te, rule, side, h, use_mc, RAW[h]), COST[h])})
            res["best_on_train"] = best
            report["results"][f"{sname} {h}D"] = res

    # 3) single-filter effects on the whole period (base variant, MC calls): what each rule does alone
    eff = {}
    for h in (1, 5):
        for side, sname in ((1, "BUY"), (-1, "SELL")):
            for k in ("confirm", "gap", "stale", "vix", "trend"):
                for val in GRID[k]:
                    if val in (None, False):
                        continue
                    rule = {**BASE_RULE, k: val}
                    for part, sel in (("train", lambda r: r["day"] < cut), ("test", lambda r: r["day"] >= cut)):
                        rs = [r for r in by_var["base"] if sel(r)]
                        eff[f"{sname} {h}D {k}={val} {part}"] = score(trades_for(rs, rule, side, h, True), COST[h])
    report["single_filters"] = eff

    out = ROOT / "reports" / "bt_analysis.json"
    out.write_text(json.dumps(report, indent=1, default=str))
    for name, res in report["results"].items():
        print(f"\n== {name} ({res['tested_rule_sets']} rule sets)")
        print("  current rules   train", res["current_rules"]["train"], "\n                  test ", res["current_rules"]["test"])
        for b in res["best_on_train"][:3]:
            print(f"  {b['variant']:5} mc={int(b['monte_carlo'])} {b['rule']}\n     train {b['train']}\n     test  {b['test']}")
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "reports" / "bt_rows.csv")
