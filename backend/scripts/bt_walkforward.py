"""Monthly walk-forward of the whole rule-picking process, as a trader would live it.

For every month from March 2026 on, pick the rule with the best record on ALL earlier data only, then
trade that month with it. The months it trades were never used to pick its rule, so the stitched
record (9+ months) is an honest estimate of what the process earns - much more than the single
4-month test third. Plain intraday shorts (what a 15k account trades), realistic cost 0.136%,
a day without trades counts as 0.

Candidate rule = news variant (base / Jev-weighted) x signal floor x top-k x market-regime filters
known before 09:15: India VIX percentile, Nifty's opening gap (pre-open auction), Nifty's 5-day trend.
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
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bt_analyze import load  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
COST = 0.00136
GRID = {"variant": ["base", "jevsoft"], "min_net": [0.3, 0.5], "k": [3, 5, 99],
        "vix": [None, 0.5, 0.66, 0.8], "ngap": [None, 0.0, 0.003], "trend": [None, 0.0, 0.01]}
START = "2026-03"


def prepare() -> tuple[dict, list[str]]:
    rows = load(ROOT / "reports/bt_rows.csv")
    nx = json.loads((ROOT / "cache/prices/_NSEI.json").read_text())
    nd = sorted(nx)
    ngap = {nd[i]: nx[nd[i]][0] / nx[nd[i - 1]][3] - 1 for i in range(1, len(nd))}
    by = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r["call_h1"] not in ("SELL", "STRONG SELL") or r["r_oc"] is None:
            continue
        for f in ("velocity", "nifty_tr5"):
            v = r.get(f)
            r[f] = float(v) if v not in (None, "") else None
        r["ngap"] = ngap.get(r["day"])
        by[r["variant"]][r["day"]].append(r)
    days = sorted({r["day"] for r in rows})
    return by, days


def day_ret(lst: list[dict], p: dict) -> float | None:
    """Return of the day's trades under rule p (None = no trade that day)."""
    if not lst:
        return None
    r0 = lst[0]
    if p["vix"] is not None and r0["vix_pct"] is not None and r0["vix_pct"] > p["vix"]:
        return None
    if p["ngap"] is not None and r0["ngap"] is not None and r0["ngap"] > p["ngap"]:
        return None
    if p["trend"] is not None and r0["nifty_tr5"] is not None and r0["nifty_tr5"] > p["trend"]:
        return None
    sel = [r for r in lst if abs(r["net"]) >= p["min_net"]]
    sel = sorted(sel, key=lambda r: -(r["velocity"] or 0))[:p["k"]]
    if not sel:
        return None
    return float(np.mean([-r["r_oc"] - COST for r in sel]))


def series(by, days, p) -> dict[str, float]:
    return {d: (day_ret(by[p["variant"]].get(d, []), p) or 0.0) for d in days}


def tstat(x) -> float:
    x = np.array(x)
    return float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x)))) if len(x) > 2 and x.std(ddof=1) > 0 else 0.0


def main() -> None:
    by, days = prepare()
    cands = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    ser = {i: series(by, days, p) for i, p in enumerate(cands)}
    months = sorted({d[:7] for d in days if d[:7] >= START})
    oos, picks = {}, []
    for m in months:
        past = [d for d in days if d[:7] < m]
        best = max(range(len(cands)), key=lambda i: (tstat([ser[i][d] for d in past]), -cands[i]["k"]))
        picks.append({"month": m, "rule": cands[best], "past_t": round(tstat([ser[best][d] for d in past]), 2)})
        for d in days:
            if d[:7] == m:
                oos[d] = ser[best][d]
    base = next(i for i, p in enumerate(cands) if p == {"variant": "jevsoft", "min_net": 0.3, "k": 99, "vix": None,
                                                         "ngap": None, "trend": None})
    o = [oos[d] for d in sorted(oos)]
    b = [ser[base][d] for d in sorted(oos)]
    res = {"process": {"days": len(o), "traded_days": sum(1 for x in o if x != 0), "avg_day_pct": round(np.mean(o) * 100, 3),
                       "t": round(tstat(o), 2), "months_positive": None},
           "baseline_all_calls": {"avg_day_pct": round(np.mean(b) * 100, 3), "t": round(tstat(b), 2)},
           "monthly": {}, "picks": picks}
    for m in months:
        mo = [oos[d] for d in oos if d[:7] == m]
        mb = [ser[base][d] for d in oos if d[:7] == m]
        res["monthly"][m] = {"process_pct": round(sum(mo) * 100, 2), "baseline_pct": round(sum(mb) * 100, 2)}
    res["process"]["months_positive"] = f"{sum(v['process_pct'] > 0 for v in res['monthly'].values())}/{len(months)}"
    # the rule the process would carry into live trading now (picked on all data)
    final = max(range(len(cands)), key=lambda i: (tstat(list(ser[i].values())), -cands[i]["k"]))
    res["live_rule"] = {"rule": cands[final], "full_t": round(tstat(list(ser[final].values())), 2)}
    print(json.dumps({k: v for k, v in res.items() if k != "picks"}, indent=1))
    for pk in picks:
        print(pk)
    (ROOT / "reports/bt_walkforward.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()


def rupees(capital: float = 15000, lev: float = 3, k_cap: int | None = None, compound: bool = False) -> dict:
    """The walk-forward process traded in rupees by a small account (trader_sim's costs and fills)."""
    import trader_sim as T

    res = json.loads((ROOT / "reports/bt_walkforward.json").read_text())
    by, days = prepare()
    pick = {p["month"]: p["rule"] for p in res["picks"]}
    sel = {}
    for d in days:
        p = pick.get(d[:7])
        if not p:
            continue
        lst = by[p["variant"]].get(d, [])
        if day_ret(lst, p) is None:
            continue
        chosen = sorted([r for r in lst if abs(r["net"]) >= p["min_net"]], key=lambda r: -(r["velocity"] or 0))
        k = min(p["k"], k_cap or 99)
        sel[d] = chosen[:k]
    trades = T.simulate(sel, capital, lev, 0.0003, True, stop_mult=2.5, entry_slip=0.0, compound=compound)
    return T.summarize(trades, capital, "2026-03-01")


def apply(k_cap: int = 5) -> dict:
    """Write the process's live rule into rules.json (SELL 1D) with its walk-forward record: the
    record comes only from months traded with rules picked on earlier data."""
    res = json.loads((ROOT / "reports/bt_walkforward.json").read_text())
    by, days = prepare()
    pick = {p["month"]: p["rule"] for p in res["picks"]}
    plain, hedged, trades = [], [], []
    for d in days:
        p = pick.get(d[:7])
        if not p:
            continue
        lst = by[p["variant"]].get(d, [])
        if day_ret(lst, p) is None:
            plain.append([d, 0.0, 0]); hedged.append([d, 0.0, 0])
            continue
        sel = sorted([r for r in lst if abs(r["net"]) >= p["min_net"]], key=lambda r: -(r["velocity"] or 0))[:min(p["k"], k_cap)]
        rp = [-r["r_oc"] * 100 - COST * 100 for r in sel]
        rh = [-r["x_oc"] * 100 - COST * 100 for r in sel if r["x_oc"] is not None]
        plain.append([d, round(float(np.mean(rp)), 3), len(sel)])
        hedged.append([d, round(float(np.mean(rh)), 3) if rh else 0.0, len(sel)])
        trades += [(d, x) for x in rp]
    cal = np.array([x for _, x, _ in plain])
    traded = [x for _, x, n in plain if n]
    a = np.array([x for _, x in trades])
    test = {"n": len(a), "days": len(traded), "calendar_days": len(cal), "hit": round(float((a > 0).mean()), 3),
            "avg_pct": round(float(a.mean()), 3), "t_day": round(tstat(cal), 2),
            "days_pos": round(float(np.mean(np.array(traded) > 0)), 3),
            "avg_traded_day_pct": round(float(np.mean(traded)), 3),
            "basis": "monthly walk-forward Mar-Dec 2026: each month traded with the rule picked on earlier months; "
                     "plain intraday shorts after 0.136% cost; t over all calendar days (no-trade days = 0)"}
    live = res["live_rule"]["rule"]
    rp_ = ROOT / "app/signals/data/rules.json"
    cfg = json.loads(rp_.read_text())
    c = cfg["calls"]["SELL 1D"]
    c.pop("test_all", None)
    c["rule"] = {"min_net": live["min_net"], "confirm": None, "gap": None, "stale": None, "vix": live["vix"],
                 "ngap": live["ngap"], "trend": False, "jev_trade": None}
    c["rank"] = {"by": "velocity", "top": k_cap, "note": f"take the {k_cap} calls with the fastest-spreading news",
                 "test": test}
    c["test"] = test
    c["tradable"] = True
    c["verdict"] = "proven (walk-forward)" if test["t_day"] >= 2 else "paper"
    c["daily"] = {"plain": plain, "hedged": hedged, "test_from": plain[0][0] if plain else None}
    c["walkforward"] = {"monthly": res["monthly"], "picks": res["picks"]}
    cfg["variant"], cfg["jev_mode"] = live["variant"], {"jevsoft": "soft", "base": ""}[live["variant"]]
    cfg["note"] = ("SELL 1D: FIOS news SELL calls (Jev-weighted headlines), top 5 by news velocity, traded only in "
                   "calm markets (India VIX at or below its 66th percentile of the past year) and not when Nifty "
                   "opens more than 0.3% up. Record = monthly walk-forward, plain shorts after costs.")
    rp_.write_text(json.dumps(cfg, indent=1))
    print("applied", c["rule"], test)
    return test
