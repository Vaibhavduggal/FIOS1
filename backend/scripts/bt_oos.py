"""FIOS on years it has never seen (2022-2025): today's system, frozen, replayed on older news and prices.

Everything FIOS uses today was chosen on Dec 2025 - Dec 2026 news. Here the same engine, Jev soft weights,
universe and SELL 1D rule run on another period (built by bt_collect / bt_jev / bt_run with
FIOS_BT_CACHE=cache/bt2022). Pre-registered before any 2022-25 result was seen (12 Dec 2026):

  S1  FROZEN    today's live rule exactly: Jev-soft SELL calls |net| >= 0.3, VIX pct <= 0.66,
                Nifty gap <= +0.3%, top 5 by news velocity. No re-fitting on the new years.
  S1L AS LIVE   S1 + the Sector Memory learner with its monthly guard and catastrophe switch,
                learning from scratch on the new years (pool._pick_day, as sim_real_year).
  S2  RE-PICK   the monthly re-pick of the rule from the 216 candidates, using only earlier days
                of the new period (frozen rule until 60 days of history exist).
  S3  NO JEV    S1 on the candidates built without Jev.

Each: average after-cost return per day (0 on days without trades), t, traded days, by year; plus the
rupee simulation (₹15k, charges, stops, kill switch; sim_real_year.run) and a selection test (each pick
replaced by a random stock from that day's FIOS universe, same days, 1,000 runs). Then the losses taken
apart: by year, driver, sector, VIX, Nifty trend and gap, weekday, signal strength, Jev materiality.

    FIOS_BT_CACHE=cache/bt2022 python scripts/bt_oos.py reports/bt_rows_2022.csv -> reports/bt_oos_2022.json
"""
from __future__ import annotations

import csv
import json
import math
import os
import random
import statistics as st
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import sim_real_year as S  # noqa: E402
from app.signals import pool  # noqa: E402

CACHE = ROOT / os.getenv("FIOS_BT_CACHE", "cache")
FROZEN = {"min_net": 0.3, "k": 5, "vix": 0.66, "ngap": 0.003, "trend": None}


def tstat(x):
    return round(pool.tstat(x), 2) if len(x) > 2 else 0.0


def build_days(rows: list[dict], variant: str) -> dict:
    nx = json.loads((CACHE / "prices" / "_NSEI.json").read_text())
    nd = sorted(nx)
    ngap = {nd[i]: nx[nd[i]][0] / nx[nd[i - 1]][3] - 1 for i in range(1, len(nd))}
    noc = {d: nx[d][3] / nx[d][0] - 1 for d in nd}
    days: dict[str, dict] = {}
    for r in rows:
        if r["variant"] != variant:
            continue
        d = days.setdefault(r["day"], {"cands": [], "universe": []})
        for f in ("vix_pct", "nifty_tr5"):
            if r.get(f) not in (None, "") and d.get(f) is None:
                d[f] = round(float(r[f]), 5)
        if r["r_oc"] in (None, ""):
            continue
        d["universe"].append(float(r["r_oc"]))
        if r["call_h1"] in ("SELL", "STRONG SELL"):
            v = r.get("velocity")
            d["cands"].append({"t": r["ticker"], "net": round(float(r["net"]), 3),
                               "vel": float(v) if v not in (None, "") else None, "r_oc": round(float(r["r_oc"]), 5),
                               "row": r})
    for d, rec in days.items():
        rec["ngap"] = round(ngap[d], 5) if d in ngap else None
        rec["nifty_oc"] = noc.get(d)
    return days


def picks_fixed(days: dict, rule: dict) -> dict[str, list[dict]]:
    out = {}
    for d in sorted(days):
        x = days[d]
        ok = pool._passes(x, rule) if hasattr(pool, "_passes") else True
        sel = []
        if ok:
            sel = [c for c in x["cands"] if abs(c["net"]) >= rule["min_net"]]
            sel = sorted(sel, key=lambda c: -(c.get("vel") or 0))[:min(rule["k"], pool.K_CAP)]
        out[d] = sel
    return out


def series(days: dict, picks: dict) -> dict[str, float]:
    return {d: (sum(-c["r_oc"] - pool.COST for c in picks[d]) / len(picks[d]) if picks[d] else 0.0) for d in sorted(days)}


def summ(ser: dict[str, float]) -> dict:
    v = list(ser.values())
    traded = [x for x in v if x]
    h = len(v) // 2
    by_year = defaultdict(list)
    for d, x in ser.items():
        by_year[d[:4]].append(x)
    return {"days": len(v), "traded_days": len(traded), "avg_day_pct": round(100 * st.mean(v), 3) if v else None,
            "t": tstat(v), "per_traded_day_pct": round(100 * st.mean(traded), 3) if traded else None,
            "win_days": round(sum(x > 0 for x in traded) / len(traded), 3) if traded else None,
            "halves_sum_pct": [round(100 * sum(v[:h]), 1), round(100 * sum(v[h:]), 1)],
            "by_year": {y: {"avg_day_pct": round(100 * st.mean(x), 3), "t": tstat(x),
                            "traded": sum(1 for a in x if a), "sum_pct": round(100 * sum(x), 1)}
                        for y, x in sorted(by_year.items())}}


def selection_test(days: dict, picks: dict, n=1000, seed=4) -> dict:
    rng = random.Random(seed)
    real = [(-c["r_oc"] - pool.COST) for d in picks for c in picks[d]]
    if not real:
        return {}
    g = st.mean(real)
    null = []
    for _ in range(n):
        xs = [-rng.choice(days[d]["universe"]) - pool.COST for d in picks for _ in picks[d] if days[d]["universe"]]
        null.append(st.mean(xs))
    return {"trades": len(real), "avg_trade_pct": round(100 * g, 3), "random_stocks_avg_pct": round(100 * st.mean(null), 3),
            "p_selection": round((sum(x >= g for x in null) + 1) / (n + 1), 4)}


def breakdown(picks: dict, days: dict) -> dict:
    """Per-trade after-cost short returns grouped by what was known at entry."""
    tr = []
    for d, sel in picks.items():
        x = days[d]
        for rank, c in enumerate(sel):
            r = c["row"]
            tr.append({"ret": -c["r_oc"] - pool.COST, "year": d[:4], "month": d[5:7], "driver": r.get("lead_driver") or "?",
                       "sector": r.get("sector") or "?", "vix": x.get("vix_pct"), "trend": x.get("nifty_tr5"),
                       "ngap": x.get("ngap"), "wd": date.fromisoformat(d).strftime("%a"), "net": abs(c["net"]),
                       "vel": c.get("vel"), "rank": rank + 1, "nifty_oc": x.get("nifty_oc"),
                       "jev": float(r["jev_moves"]) if r.get("jev_moves") not in (None, "") else None,
                       "sigma": float(r["sigma_d"]) if r.get("sigma_d") not in (None, "") else None,
                       "pre_sig": float(r["pre_sig"]) if r.get("pre_sig") not in (None, "") else None,
                       "lo": float(r["lo_oc"]) if r.get("lo_oc") not in (None, "") else None,
                       "hi": float(r["hi_oc"]) if r.get("hi_oc") not in (None, "") else None})

    def grp(key, buckets=None):
        g = defaultdict(list)
        for t in tr:
            v = t[key]
            if buckets:
                if v is None:
                    k = "n/a"
                else:
                    k = next((lab for lab, lo, hi in buckets if lo <= v < hi), "other")
            else:
                k = v
            g[k].append(t["ret"])
        return {k: {"n": len(v), "avg_pct": round(100 * st.mean(v), 3), "t": tstat(v), "sum_pct": round(100 * sum(v), 1)}
                for k, v in sorted(g.items(), key=lambda kv: str(kv[0]))}

    inf = math.inf
    out = {
        "trades": len(tr),
        "year": grp("year"), "month": grp("month"), "weekday": grp("wd"),
        "driver": grp("driver"), "sector": grp("sector"),
        "vix_pct": grp("vix", [("<0.2", -inf, 0.2), ("0.2-0.4", 0.2, 0.4), ("0.4-0.55", 0.4, 0.55), ("0.55-0.66", 0.55, 0.67)]),
        "nifty_trend_5d": grp("trend", [("< -2%", -inf, -0.02), ("-2..0%", -0.02, 0), ("0..+2%", 0, 0.02), ("> +2%", 0.02, inf)]),
        "nifty_gap": grp("ngap", [("< -0.5%", -inf, -0.005), ("-0.5..0%", -0.005, 0), ("0..+0.3%", 0, 0.0031)]),
        "net": grp("net", [("0.3-0.4", 0.3, 0.4), ("0.4-0.6", 0.4, 0.6), ("0.6+", 0.6, inf)]),
        "velocity": grp("vel", [("<0.2", -inf, 0.2), ("0.2-0.5", 0.2, 0.5), ("0.5+", 0.5, inf)]),
        "rank": grp("rank"),
        "jev_moves": grp("jev", [("<0.3", -inf, 0.3), ("0.3-0.5", 0.3, 0.5), ("0.5+", 0.5, inf)]),
        "pre_move_sigma": grp("pre_sig", [("already moved our way >1σ", 1, inf), ("0..1σ", 0, 1), ("against us", -inf, 0)]),
        "stock_vol": grp("sigma", [("<1.5%", -inf, 0.015), ("1.5-2.5%", 0.015, 0.025), ("2.5%+", 0.025, inf)]),
    }
    # how much of the result is just the market falling: the shorts vs Nifty's own open-to-close
    mk = [t for t in tr if t["nifty_oc"] is not None]
    if mk:
        out["market_part"] = {"avg_short_pct": round(100 * st.mean(t["ret"] for t in mk), 3),
                              "avg_nifty_short_pct": round(100 * st.mean(-t["nifty_oc"] for t in mk), 3),
                              "avg_vs_nifty_pct": round(100 * st.mean(t["ret"] + t["nifty_oc"] for t in mk), 3)}
    return out


def main(rows_path: str, out_path: str) -> None:
    rows = list(csv.DictReader(open(rows_path)))
    dj, db = build_days(rows, "jevsoft"), build_days(rows, "base")
    sigma = {(r["day"], r["ticker"]): float(r["sigma_d"]) for r in rows
             if r["variant"] == "jevsoft" and r["sigma_d"] not in ("", None)}
    R: dict = {"period": [min(dj), max(dj)], "frozen_rule": FROZEN}

    p1 = picks_fixed(dj, FROZEN)
    R["S1_frozen"] = summ(series(dj, p1))
    R["S1_frozen"]["selection"] = selection_test(dj, p1)
    R["S3_no_jev"] = summ(series(db, picks_fixed(db, FROZEN)))

    # S1L: frozen rule + Sector Memory learner, guard and catastrophe switch (pool, as live)
    real_pick, real_start = pool.pick, pool.EVAL_START
    pool.EVAL_START = min(dj)[:7]
    pool.pick = lambda days, before=None: {"rule": dict(FROZEN), "past_t": 0.0}
    seedlike = {d: {k: v for k, v in x.items() if k != "universe"} for d, x in dj.items()}
    pl = S.picks_by_day(seedlike)
    R["S1L_as_live"] = summ(series(dj, {d: pl.get(d, []) for d in dj}))

    # S2: monthly re-pick on the new period's own history
    def repick(days, before=None):
        hist = [d for d in days if before is None or d < before]
        return real_pick(days, before) if len(hist) >= 60 else {"rule": dict(FROZEN), "past_t": 0.0}
    pool.pick = repick
    months = sorted({d[:7] for d in dj})
    p2 = {}
    for m in months:
        rule = repick(seedlike, m)["rule"]
        rule = {**rule, "k": min(rule["k"], pool.K_CAP)}
        for d, sel in picks_fixed({d: dj[d] for d in dj if d[:7] == m}, rule).items():
            p2[d] = sel
    R["S2_repick"] = summ(series(dj, p2))
    R["S2_rules_by_year"] = {y: sorted({json.dumps(repick(seedlike, m)["rule"], sort_keys=True) for m in months if m[:4] == y})
                             for y in sorted({m[:4] for m in months})}
    pool.pick, pool.EVAL_START = real_pick, real_start

    # rupees: the trader following the live system (S1L picks), ₹15k, charges, stops, kill switch
    R["rupees_as_live"] = {k: v for k, v in S.run({d: pl.get(d, []) for d in dj}, sigma, True, False).items()}
    R["rupees_frozen_no_learner"] = {k: v for k, v in S.run(p1, sigma, True, False).items()}
    # real-life friction on the live-like trader: 15% of days missed at random (200 runs), and fills 0.1% worse
    live_picks = {d: pl.get(d, []) for d in dj}
    rng = random.Random(9)
    ends = sorted(S.run({d: (v if rng.random() > 0.15 else []) for d, v in live_picks.items()}, sigma, True, False)["end_rs"]
                  for _ in range(200))
    R["rupees_missed_15pct_days"] = {"median_end_rs": ends[100], "p5_end_rs": ends[10], "p95_end_rs": ends[190]}
    e0, s0 = S.EXIT_1515, S.STOP_SLIP
    S.EXIT_1515, S.STOP_SLIP = e0 + 0.001, 0.003
    R["rupees_worse_fills"] = {k: v for k, v in S.run(live_picks, sigma, True, False).items()}
    S.EXIT_1515, S.STOP_SLIP = e0, s0
    R["breakdown_S1_frozen"] = breakdown(p1, dj)
    Path(out_path).write_text(json.dumps(R, indent=1, default=str))
    for k in ("S1_frozen", "S1L_as_live", "S2_repick", "S3_no_jev"):
        print(k, json.dumps({a: b for a, b in R[k].items() if a != "by_year"}))
        print("   by year", json.dumps(R[k]["by_year"]))
    print("rupees_missed_15pct_days", R["rupees_missed_15pct_days"])
    for k in ("rupees_as_live", "rupees_frozen_no_learner", "rupees_worse_fills"):
        print(k, json.dumps({a: R[k][a] for a in ("start", "end", "end_rs", "return_pct", "nifty_same_period_pct",
                                                   "max_drawdown_pct", "trades", "win_rate", "worst_day_rs")}))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "reports" / "bt_rows.csv"),
         sys.argv[2] if len(sys.argv) > 2 else str(ROOT / "reports" / "bt_oos_check.json"))
