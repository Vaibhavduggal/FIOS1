"""The live SELL 1D system, replayed from 2022 like real life (analysis only).

Uses the code the server runs (app.signals.limitlearn: running ridge sums, limit_gap, tick_up) on the
replayed news (GDELT + Jev soft weights, as bt_run.py builds it) and real NSE prices:

  learning   the model starts empty and learns every finished day; each month trades on a model fitted
             on all earlier days only (first trading month 2022-07, after a 6-month warm-up)
  orders     each day the top 5 SELL calls by predicted after-cost result at an unchanged open, each a
             SELL LIMIT at the model's break-even open, rounded UP to the 0.05 tick, from yesterday's close
  fills      the official open, only if open >= limit; SL-M stop max(2.5 sigma, 1%) above the fill
             (0.1% slip); else bought back at 15:15 (close + 0.047%); exact NSE intraday charges
  account    Rs15,000, whole shares sized at yesterday's close, 95% of buying power, compounding;
             kill switch: no real trades while fewer than 9 of the last 20 paper trades won

Risk controls, fixed before any result (12 Dec 2026):
  leverage   1x, 2x, 3x
  sizing     equal  - each order gets the same rupees (as live)
             risk   - each order gets rupees inversely proportional to its stop distance (same rupee risk)
  month cap  no new trades for the rest of a month once the month is down 6% of its starting equity
Also: the same model on candidates built WITHOUT Jev (base variant) - what Jev adds; and fills 0.1% worse.

    python scripts/bt_live_replay.py -> reports/bt_live_replay.json
"""
from __future__ import annotations

import csv
import json
import math
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import bt_learn as L  # noqa: E402
import train_limit_model as T  # noqa: E402
from app.signals import limitlearn as LL  # noqa: E402
from app.signals import playbook  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

FIRST = "2022-07"
EXIT_1515, STOP_SLIP = 0.00047, 0.001
_px: dict = {}


def prices(cache: str, t: str) -> dict:
    k = (cache, t)
    if k not in _px:
        f = ROOT / cache / "prices" / f"{STOCK_BY_TICKER[t].yahoo}.json"
        _px[k] = json.loads(f.read_text()) if f.exists() else {}
    return _px[k]


def replay(days: dict, sectors: list[str]) -> dict[str, list[dict]]:
    """day -> the orders the live code would have placed (each with its limit price)."""
    order = sorted(days)
    s = LL.Sums(len(LL.BASE) + len(sectors) + len(LL.DRIVERS))
    model, cur, out = None, None, {}
    for d in order:
        if d[:7] != cur:
            cur = d[:7]
            model = s.fit() if s.n > 200 else None
        x = days[d]
        if model is not None and d[:7] >= FIRST:
            opts = []
            for c in x["cands"]:
                raw = T.raw(x, c)
                strict = c["pre"] - c["gsig"]          # move since the news up to yesterday's close
                raw["pre"] = strict
                p0, g = LL.limit_gap(model, LL.vector(raw, sectors), strict, c["sig"])
                if g is not None:
                    opts.append((p0, g, c))
            opts.sort(key=lambda t: -t[0])
            out[d] = [{"c": c, "g": g, "p0": p0} for p0, g, c in opts[:LL.K]]
        for c in x["cands"]:   # the day settles: the model learns it (full pre: move up to the open)
            s.add(LL.vector(T.raw(x, c), sectors), LL.target(c["r_oc"]))
    return out


def simulate(orders, days, sigma, cache_of, lev=3.0, sizing="equal", month_cap=None, worse=0.0):
    nifty = {}
    for cch in set(cache_of.values()):
        nifty.update(json.loads((ROOT / cch / "prices" / "_NSEI.json").read_text()))
    eq = peak = 15000.0
    max_dd, wins, months = 0.0, [], defaultdict(float)
    m_start, m_cur, m_stop = eq, None, False
    st_ = {"orders": 0, "filled": 0, "trades": 0, "won": 0, "stopped": 0, "charges": 0.0, "kill_days": 0}
    for d in sorted(orders):
        if d[:7] != m_cur:
            m_cur, m_start, m_stop = d[:7], eq, False
        cache = cache_of[d]
        rows = []
        for o in orders[d]:
            c = o["c"]
            px = prices(cache, c["t"])
            ds = sorted(px)
            if d not in px or ds.index(d) == 0:
                continue
            pc = px[ds[ds.index(d) - 1]][3]
            lim = LL.tick_up(pc * math.exp(o["g"]))
            if o["g"] <= LL.GRID[0] + 1e-9:
                lim = 0.0
            st_["orders"] += 1
            op, hi, lo, cl = px[d]
            if op < lim - 1e-9:
                continue  # SELL LIMIT not reached at the open: no trade
            st_["filled"] += 1
            sp = max(2.5 * sigma.get((d, c["t"]), 0.02), 0.01)
            rows.append((c, pc, op, hi, cl, sp))
        kill = len(wins) >= 20 and sum(wins[-20:]) < 9
        st_["kill_days"] += bool(rows) and kill
        live = not kill and not m_stop
        pnl_day = 0.0
        if rows:
            n = len(orders[d])  # buying power is split across the orders placed (margin is blocked at entry)
            w = [1.0 / r[5] for r in rows] if sizing == "risk" else [1.0] * len(rows)
            wsum_all = sum(w) * n / len(rows)  # unfilled orders keep their share idle, as live
            for (c, pc, op, hi, cl, sp), wi in zip(rows, w):
                alloc = eq * lev * 0.95 * wi / wsum_all
                stop = op * (1 + sp)
                if hi >= stop:
                    ex, stopped = stop * (1 + STOP_SLIP + worse), True
                else:
                    ex, stopped = cl + (EXIT_1515 + worse) * op, False
                wins.append((op - ex) / op > 0.00106)
                qty = int(alloc // pc)
                if qty < 1 or not live:
                    continue
                chg = playbook.charges(qty * op)
                p = qty * (op - ex) - chg
                pnl_day += p
                st_["trades"] += 1
                st_["won"] += p > 0
                st_["stopped"] += stopped
                st_["charges"] += chg
        eq += pnl_day
        months[d[:7]] += pnl_day
        if month_cap is not None and eq < m_start * (1 - month_cap):
            m_stop = True
        peak = max(peak, eq)
        max_dd = max(max_dd, 1 - eq / peak)
    # monthly returns on the month's starting equity
    e, mret = 15000.0, {}
    for m in sorted(months):
        mret[m] = months[m] / e
        e += months[m]
    mv = list(mret.values())
    first, last = min(orders), max(orders)
    return {"end_rs": round(eq), "max_dd_pct": round(100 * max_dd, 1),
            "months": len(mv), "months_up": round(sum(x > 0 for x in mv) / len(mv), 2),
            "avg_month_pct": round(100 * st.mean(mv), 2), "median_month_pct": round(100 * st.median(mv), 2),
            "worst_month_pct": round(100 * min(mv), 1), "best_month_pct": round(100 * max(mv), 1),
            "cagr_pct": round(100 * ((eq / 15000) ** (365.25 / max(1, (date_(last) - date_(first)).days)) - 1), 1),
            "fill_rate": round(st_["filled"] / max(1, st_["orders"]), 2), "trades": st_["trades"],
            "win_rate": round(st_["won"] / max(1, st_["trades"]), 3), "stopped": st_["stopped"],
            "charges_rs": round(st_["charges"]), "kill_days": st_["kill_days"],
            "by_year_pct": {y: round(100 * (math.prod(1 + v for m, v in mret.items() if m[:4] == y) - 1), 1)
                            for y in sorted({m[:4] for m in mret})},
            "_months": {m: round(100 * v, 2) for m, v in mret.items()}}


def date_(d):
    from datetime import date
    return date.fromisoformat(d)


def load_base():
    """The same candidates built without Jev (variant base), in bt_learn's format."""
    import os
    os.environ["FIOS_LEARN_STRICT"] = "0"
    days = {}
    for rows_path, cache in L.SETS:
        nx = json.loads((ROOT / cache / "prices" / "_NSEI.json").read_text())
        nd = sorted(nx)
        ngap = {nd[i]: nx[nd[i]][0] / nx[nd[i - 1]][3] - 1 for i in range(1, len(nd))}
        for r in csv.DictReader(open(ROOT / rows_path)):
            if r["variant"] != "base":
                continue
            d = r["day"]
            x = days.setdefault(d, {"cands": [], "vix_pct": None, "ngap": ngap.get(d), "nifty_tr5": None})
            if r["vix_pct"] not in ("", None) and x["vix_pct"] is None:
                x["vix_pct"], x["nifty_tr5"], x["nifty_tr20"] = L.f(r["vix_pct"]), L.f(r["nifty_tr5"]), L.f(r["nifty_tr20"])
            if r["call_h1"] not in ("SELL", "STRONG SELL") or r["r_oc"] in ("", None) or r["ticker"] in L.NOT_INTRADAY:
                continue
            x["cands"].append({"t": r["ticker"], "net": L.f(r["net"]), "vel": L.f(r["velocity"]), "r_oc": float(r["r_oc"]),
                               "jev": "", "sig": L.f(r["sigma_d"], 0.02), "pre": L.f(r["pre_sig"]), "gsig": L.f(r["gap_sig"]),
                               "age": L.f(r["lead_age_h"]), "nev": L.f(r["n_events"]), "pub": L.f(r["publishers"]),
                               "lint": L.f(r["lead_int"]), "sector": r["sector"] or "?", "driver": r["lead_driver"] or "?"})
    return days


def main():
    days, sigma, cache_of, sectors = L.load()
    # data check: how much of the news behind the candidates Jev judged, by year
    jev_cov = defaultdict(lambda: [0, 0])
    for d, x in days.items():
        for c in x["cands"]:
            jev_cov[d[:4]][0] += c["jev"] not in ("", None)
            jev_cov[d[:4]][1] += 1
    cov = {y: f"{a / b:.0%} of {b} SELL calls" for y, (a, b) in sorted(jev_cov.items())}
    print("Jev judged the lead news of:", cov, flush=True)
    orders = replay(days, sectors)
    res = {"jev_coverage": cov, "first_trading_month": FIRST, "runs": {}}
    runs = [("3x equal (as live)", 3.0, "equal", None, 0.0), ("2x equal", 2.0, "equal", None, 0.0),
            ("1x equal", 1.0, "equal", None, 0.0), ("3x risk-sized", 3.0, "risk", None, 0.0),
            ("2x risk-sized", 2.0, "risk", None, 0.0), ("3x equal + month cap", 3.0, "equal", 0.06, 0.0),
            ("2x risk-sized + month cap", 2.0, "risk", 0.06, 0.0), ("3x equal, fills 0.1% worse", 3.0, "equal", None, 0.001),
            ("2x risk-sized, fills 0.1% worse", 2.0, "risk", None, 0.001)]
    for name, lev, sz, cap, worse in runs:
        r = simulate(orders, days, sigma, cache_of, lev, sz, cap, worse)
        res["runs"][name] = r
        print(name, json.dumps({k: v for k, v in r.items() if not k.startswith("_")}), flush=True)
    # halves: does the same choice win in both halves of the period?
    base_days = load_base()
    base_orders = replay(base_days, sectors)
    r = simulate(base_orders, base_days, sigma, {d: cache_of.get(d, "cache") for d in base_days}, 3.0, "equal")
    res["no_jev_3x_equal"] = r
    print("NO JEV 3x equal", json.dumps({k: v for k, v in r.items() if not k.startswith("_")}), flush=True)
    (ROOT / "reports" / "bt_live_replay.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
