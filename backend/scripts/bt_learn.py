"""A self-learning layer for SELL 1D, tested walk-forward from 2022 like real life (analysis only).

Why: the Sector Memory learner (one number per sector, 2026 only) lost to the plain ranking in every period,
and the frozen rule had no edge in 2022-23. Here FIOS learns from every SELL call it has ever made: a model
of the after-cost short result from what is known before the open, retrained at the start of every month
on ALL earlier days (2022 onwards), and only used on the month after. Nothing from the month it trades is
ever in its training data.

Design fixed before any result was seen (12 Dec 2026):
  data      jevsoft candidates (SELL / STRONG SELL 1D calls) 2022-01 .. 2025-11 (cache/bt2022) and
            2025-12 .. 2026-12 (cache), after-cost short return -r_oc - COST as the target (clipped +-5%)
  features  day: VIX percentile, Nifty gap, Nifty 5d and 20d trend
            stock: |net|, news velocity, Jev materiality (+ missing flag), daily sigma, move already made
            (pre_sig), lead age, number of events, publishers, lead intensity, sector and driver dummies
  models    R ridge (alpha 30) and G small gradient boosting (depth 3, 200 trees, leaf >= 200)
  trading   each day: candidates the model expects to make money after costs, best first, at most 5;
            a day with none is skipped (the model also learns WHEN not to trade)
  rails     "+rails": also the frozen safety filters (VIX pct <= 0.66, Nifty gap <= +0.3%, |net| >= 0.3)
  warm-up   first trading month 2023-01 (trained on all of 2022)
  scored    2023, 2024-25, Dec 2025 - Dec 2026 separately, vs the frozen rule on the same days;
            rupees as a real trader (sim_real_year.run: Rs15k, 3x, whole shares, charges, stops, 15:15 exit,
            kill switch), plus fills 0.1% worse

    python scripts/bt_learn.py   -> reports/bt_learn.json
"""
from __future__ import annotations

import csv
import json
import math
import os
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import sim_real_year as S  # noqa: E402
from app.signals import pool  # noqa: E402
from app.signals.universe import NOT_INTRADAY  # noqa: E402

SETS = [("reports/bt_rows_2022.csv", "cache/bt2022"), ("reports/bt_rows.csv", "cache")]
FROZEN = {"min_net": 0.3, "k": 5, "vix": 0.66, "ngap": 0.003, "trend": None}
DRIVERS = ["middle_east", "crude_oil", "pandemic", "russia_ukraine", "india_disaster", "natural_gas", "india_china",
           "global_risk", "rbi_rates", "india_politics", "monsoon", "china_stimulus"]
PERIODS = {"2023": ("2023-01-01", "2023-12-31"), "2024-25": ("2024-01-01", "2025-11-30"),
           "2026": ("2025-12-01", "2026-12-31")}
FIRST_MONTH = "2023-01"
# STRICT=1: only what is known before 09:15, as live decides it: the stock's move since the news up to the
# previous close (pre_sig minus the opening gap) and no Nifty opening gap.
STRICT = os.getenv("FIOS_LEARN_STRICT") == "1"


def f(x, d=0.0):
    return float(x) if x not in (None, "") else d


def load():
    days, sigma, cache_of = {}, {}, {}
    sectors = set()
    for rows_path, cache in SETS:
        nx = json.loads((ROOT / cache / "prices" / "_NSEI.json").read_text())
        nd = sorted(nx)
        ngap = {nd[i]: nx[nd[i]][0] / nx[nd[i - 1]][3] - 1 for i in range(1, len(nd))}
        for r in csv.DictReader(open(ROOT / rows_path)):
            if r["variant"] != "jevsoft":
                continue
            d = r["day"]
            if d in cache_of and cache_of[d] != cache:
                continue  # overlap between the two sets: keep the first
            cache_of[d] = cache
            x = days.setdefault(d, {"cands": [], "vix_pct": None, "ngap": ngap.get(d), "nifty_tr5": None})
            if r["vix_pct"] not in ("", None) and x["vix_pct"] is None:
                x["vix_pct"], x["nifty_tr5"], x["nifty_tr20"] = f(r["vix_pct"]), f(r["nifty_tr5"]), f(r["nifty_tr20"])
            if r["sigma_d"] not in ("", None):
                sigma[(d, r["ticker"])] = float(r["sigma_d"])
            if r["call_h1"] not in ("SELL", "STRONG SELL") or r["r_oc"] in ("", None) or r["ticker"] in NOT_INTRADAY:
                continue
            sectors.add(r["sector"] or "?")
            x["cands"].append({"t": r["ticker"], "net": f(r["net"]), "vel": f(r["velocity"]), "r_oc": float(r["r_oc"]),
                               "jev": r["jev_moves"], "sig": f(r["sigma_d"], 0.02), "pre": f(r["pre_sig"]) - (f(r["gap_sig"]) if STRICT else 0.0), "gsig": f(r["gap_sig"]),
                               "day": d, "pc": None,
                               "age": f(r["lead_age_h"]), "nev": f(r["n_events"]), "pub": f(r["publishers"]),
                               "lint": f(r["lead_int"]), "sector": r["sector"] or "?", "driver": r["lead_driver"] or "?"})
    return days, sigma, cache_of, sorted(sectors)


def feats(x: dict, c: dict, sectors: list[str]) -> list[float]:
    jm = c["jev"]
    v = [x.get("vix_pct") or 0.5, 0.0 if STRICT else (x.get("ngap") or 0.0), x.get("nifty_tr5") or 0.0, x.get("nifty_tr20") or 0.0,
         abs(c["net"]), c["vel"], f(jm), 0.0 if jm not in ("", None) else 1.0, c["sig"],
         max(-5.0, min(5.0, c["pre"])), c["age"], math.log1p(c["nev"]), math.log1p(c["pub"]), c["lint"]]
    v += [1.0 if c["sector"] == s else 0.0 for s in sectors]
    v += [1.0 if c["driver"] == dname else 0.0 for dname in DRIVERS]
    return v


def target(c):
    return max(-0.05, min(0.05, -c["r_oc"] - pool.COST))


def make(kind):
    if kind == "R":
        return Ridge(alpha=30.0)
    return HistGradientBoostingRegressor(max_depth=3, learning_rate=0.05, max_iter=200, min_samples_leaf=200,
                                         l2_regularization=1.0, random_state=0)


def rails_ok(x, c):
    return pool._passes(x, FROZEN) and abs(c["net"]) >= FROZEN["min_net"]


def walk_forward(days, sectors, kind):
    """day -> [(pred, cand)] for every candidate, each month predicted by a model trained on earlier days only."""
    order = sorted(days)
    months = sorted({d[:7] for d in order if d[:7] >= FIRST_MONTH})
    out = {}
    for m in months:
        tr = [(feats(days[d], c, sectors), target(c)) for d in order if d[:7] < m for c in days[d]["cands"]]
        X, y = np.array([a for a, _ in tr]), np.array([b for _, b in tr])
        mu, sd = X.mean(0), X.std(0) + 1e-9
        model = make(kind).fit((X - mu) / sd, y)
        for d in (d for d in order if d[:7] == m):
            cs = days[d]["cands"]
            if not cs:
                out[d] = []
                continue
            P = model.predict((np.array([feats(days[d], c, sectors) for c in cs]) - mu) / sd)
            out[d] = sorted(zip(P.tolist(), cs), key=lambda t: -t[0])
        print(f"  {kind} {m}: trained on {len(y)} past calls", flush=True)
    return out


def picks_learner(days, pred, rails):
    out = {}
    for d, lst in pred.items():
        x = days[d]
        sel = [c for p, c in lst if p > 0 and (not rails or rails_ok(x, c))]
        out[d] = sel[: pool.K_CAP]
    return out


def picks_frozen(days, only):
    out = {}
    for d in only:
        x = days[d]
        sel = [c for c in x["cands"] if rails_ok(x, c)] if pool._passes(x, FROZEN) else []
        out[d] = sorted(sel, key=lambda c: -c["vel"])[: pool.K_CAP]
    return out


def day_ret(sel):
    return sum(-c["r_oc"] - pool.COST for c in sel) / len(sel) if sel else 0.0


def tstat(v):
    return round(pool.tstat(v), 2) if len(v) > 2 else 0.0


def score(picks, days_in, sigma, cache):
    v = [day_ret(picks.get(d, [])) for d in days_in]
    traded = [x for x in v if x]
    S.PRICES = ROOT / cache / "prices"
    p = {d: picks.get(d, []) for d in days_in}
    r = S.run(p, sigma, True, False)
    e0, s0 = S.EXIT_1515, S.STOP_SLIP
    S.EXIT_1515, S.STOP_SLIP = e0 + 0.001, 0.003
    rw = S.run(p, sigma, True, False)
    S.EXIT_1515, S.STOP_SLIP = e0, s0
    return {"avg_day_pct": round(100 * st.mean(v), 3), "t": tstat(v), "traded_days": len(traded),
            "win_days": round(sum(x > 0 for x in traded) / len(traded), 3) if traded else None,
            "trades": sum(len(p[d]) for d in p), "end_rs": r["end_rs"], "max_dd_pct": r["max_drawdown_pct"],
            "worse_fills_end_rs": rw["end_rs"], "nifty_pct": r["nifty_same_period_pct"]}


def main():
    days, sigma, cache_of, sectors = load()
    print(f"{len(days)} days, {sum(len(x['cands']) for x in days.values())} SELL calls, sectors {len(sectors)}", flush=True)
    preds = {k: walk_forward(days, sectors, k) for k in ("R", "G")}
    strategies = {"F0_frozen": None,
                  "R": picks_learner(days, preds["R"], False), "R+rails": picks_learner(days, preds["R"], True),
                  "G": picks_learner(days, preds["G"], False), "G+rails": picks_learner(days, preds["G"], True)}
    res = defaultdict(dict)
    for per, (a, b) in PERIODS.items():
        din = [d for d in sorted(days) if a <= d <= b]
        cache = cache_of[din[0]]
        for name, p in strategies.items():
            p = picks_frozen(days, din) if p is None else p
            res[per][name] = score(p, din, sigma, cache)
            print(per, name, json.dumps(res[per][name]), flush=True)
    # what the ridge learned (last month's fit, standardized coefficients): which inputs it leans on
    names = ["vix_pct", "nifty_gap", "nifty_tr5", "nifty_tr20", "abs_net", "velocity", "jev_moves", "jev_missing",
             "sigma", "pre_sig", "lead_age_h", "log_events", "log_publishers", "lead_int"] + \
            [f"sector:{s}" for s in sectors] + [f"driver:{x}" for x in DRIVERS]
    tr = [(feats(days[d], c, sectors), target(c)) for d in sorted(days) for c in days[d]["cands"]]
    X, y = np.array([a for a, _ in tr]), np.array([b for _, b in tr])
    m = Ridge(alpha=30.0).fit((X - X.mean(0)) / (X.std(0) + 1e-9), y)
    coef = sorted(zip(names, (m.coef_ * 1e4).round(2).tolist()), key=lambda t: -abs(t[1]))
    out = {"design": __doc__.split("Design")[1].split("python scripts")[0].strip(), "results": res,
           "ridge_all_data_bp_per_sd": coef[:20]}
    (ROOT / "reports" / ("bt_learn_strict.json" if STRICT else "bt_learn.json")).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
