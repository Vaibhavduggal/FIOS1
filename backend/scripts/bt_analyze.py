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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parent.parent
COST = {1: 0.0010, 5: 0.0030}  # round trip: brokerage + STT + slippage (intraday / futures-swing)
OUTCOME = {1: "x_oc", 5: "x_5d"}
RAW = {1: "r_oc", 5: "r_5d"}


def load(path: Path, tradable_only: bool = True) -> list[dict]:
    """Backtest rows. tradable_only drops stocks a retail account can't trade intraday or short
    (universe.NOT_INTRADAY), so rules and records reflect trades that could actually be placed."""
    rows = list(csv.DictReader(open(path)))
    if tradable_only:
        from app.signals.universe import NOT_INTRADAY
        rows = [r for r in rows if r.get("ticker") not in NOT_INTRADAY]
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
    jt = rule.get("jev_trade")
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
        if jt is not None:
            p = r.get(f"jp_h{h}")
            if not use_mc or p is None or p < jt:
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
    "jev_trade": [None, 0.5, 0.6],
}
BASE_RULE = {"min_net": 0.3, "confirm": None, "gap": None, "stale": None, "vix": None, "trend": False,
             "jev_trade": None}
CLEAN_FROM = "2026-11-01"  # after Jev's release: no chance it remembers these market moves


def attach_jev_trade(rows: list[dict]) -> int:
    f = ROOT / "cache" / "jev_trade.json"
    jt = json.loads(f.read_text()) if f.exists() else {}
    for r in rows:
        for h in (1, 5):
            call = r.get(f"call_h{h}") or "HOLD"
            if call != "HOLD":
                side = 1 if "BUY" in call else -1
                r[f"jp_h{h}"] = jt.get(f"{r['day']}|{r['ticker']}|{h}|{side}")
    return len(jt)


def main(path: Path) -> None:
    rows = load(path)
    n_jt = attach_jev_trade(rows)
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

    # 2) rule search on train, evaluated on test (vectorised: one mask per filter value)
    keys = list(GRID)
    combos = [dict(zip(keys, vals)) for vals in itertools.product(*GRID.values())]

    def arrays(rs, side, h, use_mc):
        names = ("BUY", "STRONG BUY") if side > 0 else ("SELL", "STRONG SELL")
        sel = [r for r in rs if r[OUTCOME[h]] is not None and
               ((r[f"call_h{h}"] in names) if use_mc else ((r["net"] > 0) == (side > 0)))]
        g = lambda k, d=np.nan: np.array([r[k] if r.get(k) is not None else d for r in sel], dtype=float)  # noqa: E731
        return {"day": np.array([r["day"] for r in sel]), "y": g(OUTCOME[h]) * side, "net": np.abs(g("net")),
                "pre": g("pre_sig", 0), "gap": g("gap_sig", 0), "stale": g("stale", 0), "vix": g("vix_pct", 0),
                "tr": g("nifty_tr5", 0), "jp": g(f"jp_h{h}")}

    def mask(a, rule, side):
        m = a["net"] >= rule["min_net"]
        if rule["confirm"] is not None:
            m &= a["pre"] >= -rule["confirm"]
        if rule["gap"] is not None:
            m &= a["gap"] >= -rule["gap"]
        if rule["stale"] is not None:
            m &= a["stale"] <= rule["stale"]
        if rule["vix"] is not None:
            m &= a["vix"] <= rule["vix"]
        if rule["trend"]:
            m &= (a["tr"] > 0) == (side > 0)
        if rule["jev_trade"] is not None:
            m &= a["jp"] >= rule["jev_trade"]  # NaN (no answer) fails
        return m

    def vscore(a, m, cost):
        return score(list(zip(a["day"][m], a["y"][m])), cost)

    for h in (1, 5):
        for side, sname in ((1, "BUY"), (-1, "SELL")):
            cands = []
            cache_te = {}
            for v in variants:
                for use_mc in (True, False):
                    tr = arrays([r for r in by_var[v] if r["day"] < cut], side, h, use_mc)
                    cache_te[(v, use_mc)] = arrays([r for r in by_var[v] if r["day"] >= cut], side, h, use_mc)
                    for rule in combos:
                        if rule["jev_trade"] is not None and not (v == "base" and use_mc):
                            continue
                        m = mask(tr, rule, side)
                        if m.sum() < 60 or len(set(tr["day"][m])) < 25:
                            continue
                        s_ = vscore(tr, m, COST[h])
                        cands.append((s_["t_day"], v, use_mc, rule, s_))
            cands.sort(key=lambda c: -c[0])
            res = {"tested_rule_sets": len(cands)}
            tr = arrays([r for r in by_var["base"] if r["day"] < cut], side, h, True)
            te = cache_te[("base", True)]
            res["current_rules"] = {"train": vscore(tr, mask(tr, BASE_RULE, side), COST[h]),
                                    "test": vscore(te, mask(te, BASE_RULE, side), COST[h])}
            best = []
            for t, v, use_mc, rule, s_ in cands[:8]:
                te = cache_te[(v, use_mc)]
                best.append({"variant": v, "monte_carlo": use_mc, "rule": rule, "train": s_,
                             "test": vscore(te, mask(te, rule, side), COST[h])})
            res["best_on_train"] = best
            # best per news variant (does Jev beat the plain engine?)
            per_var = {}
            for t, v, use_mc, rule, s_ in cands:
                if v not in per_var:
                    te = cache_te[(v, use_mc)]
                    per_var[v] = {"monte_carlo": use_mc, "rule": rule, "train": s_,
                                  "test": vscore(te, mask(te, rule, side), COST[h])}
            res["best_per_variant"] = per_var
            report["results"][f"{sname} {h}D"] = res

    # 3) single-filter effects on the whole period (base variant, MC calls): what each rule does alone
    eff = {}
    for h in (1, 5):
        for side, sname in ((1, "BUY"), (-1, "SELL")):
            for k in ("confirm", "gap", "stale", "vix", "trend", "jev_trade"):
                for val in GRID[k]:
                    if val in (None, False):
                        continue
                    rule = {**BASE_RULE, k: val}
                    for part, sel in (("train", lambda r: r["day"] < cut), ("test", lambda r: r["day"] >= cut)):
                        rs = [r for r in by_var["base"] if sel(r)]
                        eff[f"{sname} {h}D {k}={val} {part}"] = score(trades_for(rs, rule, side, h, True), COST[h])
    report["single_filters"] = eff

    # 4) Jev's trade check on the clean months only (after its release)
    clean = {}
    rs = [r for r in by_var["base"] if r["day"] >= CLEAN_FROM]
    for h in (1, 5):
        for side, sname in ((1, "BUY"), (-1, "SELL")):
            for thr in (None, 0.4, 0.5, 0.6):
                clean[f"{sname} {h}D jev_trade>={thr}"] = score(
                    trades_for(rs, {**BASE_RULE, "jev_trade": thr}, side, h, True), COST[h])
    report["jev_trade_clean_months"] = {"from": CLEAN_FROM, "answers": n_jt, **clean}

    # 5) final live rules: pick the news variant + rule per call type by *robust* train score
    #    (worst of the two train halves, so a rule must work in both), Monte Carlo calls only.
    #    The test period only grades the choice; it never influences it.
    mid = days[int(len(days) / 3)]
    final_by_var = {}
    for v in variants:
        picks, total = {}, 0.0
        for h in (1, 5):
            for side, sname in ((1, "BUY"), (-1, "SELL")):
                a1 = arrays([r for r in by_var[v] if r["day"] < mid], side, h, True)
                a2 = arrays([r for r in by_var[v] if mid <= r["day"] < cut], side, h, True)
                te = arrays([r for r in by_var[v] if r["day"] >= cut], side, h, True)
                trn = arrays([r for r in by_var[v] if r["day"] < cut], side, h, True)
                best = None
                for rule in combos:
                    if rule["jev_trade"] is not None and v != "base":
                        continue
                    m1, m2 = mask(a1, rule, side), mask(a2, rule, side)
                    if m1.sum() < 40 or m2.sum() < 40:
                        continue
                    s1, s2 = vscore(a1, m1, COST[h]), vscore(a2, m2, COST[h])
                    rob = min(s1["t_day"], s2["t_day"])
                    if best is None or rob > best[0]:
                        best = (rob, rule, s1, s2)
                if best is None:
                    continue
                rob, rule, s1, s2 = best
                st = vscore(trn, mask(trn, rule, side), COST[h])
                sx = vscore(te, mask(te, rule, side), COST[h])
                tradable = bool(rob >= 1.0 and sx.get("n", 0) >= 20 and sx.get("hit", 0) >= 0.53
                                and sx.get("avg_pct", 0) > 0 and sx.get("t_day", 0) >= 1.0)
                picks[f"{sname} {h}D"] = {"rule": rule, "robust_train_t": round(rob, 2), "train_halves": [s1, s2],
                                          "train": st, "test": sx, "tradable": tradable,
                                          "verdict": "proven" if tradable else "no edge out of sample"}
                total += max(rob, 0)
        final_by_var[v] = (total, picks)
    best_v = max(final_by_var, key=lambda v: final_by_var[v][0])
    rules_out = {
        "period": [days[0], days[-1]], "train": [days[0], cut], "test": [cut, days[-1]],
        "variant": best_v, "jev_mode": {"jev": "filter", "jevsoft": "soft", "jevdir": "dir"}.get(best_v, ""),
        "variant_scores": {v: round(t, 2) for v, (t, _) in final_by_var.items()},
        "costs": COST, "calls": final_by_var[best_v][1],
        "note": "Rules chosen on the first 2/3 of the year (must work in both halves); 'test' is the last 1/3, "
                "never used for the choice. Returns vs Nifty 50 from the open, after costs.",
    }
    report["final_rules"] = rules_out
    rp = ROOT / "app" / "signals" / "data" / "rules.json"
    if rp.exists():  # keep sections other scripts own (commodity calibration)
        old = json.loads(rp.read_text())
        for k in ("commodities", "commodities_meta"):
            if k in old:
                rules_out[k] = old[k]
    (ROOT / "app" / "signals" / "data" / "rules.json").write_text(json.dumps(rules_out, indent=1, default=str))
    print("\nFINAL variant:", best_v, rules_out["variant_scores"])
    for k, v in rules_out["calls"].items():
        print(f"  {k}: {v['verdict']:22} rule={v['rule']}\n     train {v['train']}\n     test  {v['test']}")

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
