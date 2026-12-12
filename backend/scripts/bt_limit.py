"""Signals the trader can act on by hand: SELL LIMIT orders in the pre-open auction (analysis only).

Why: the walk-forward learner (bt_learn.py) earned ~+0.11%/day in 2023, 2024-25 and 2026, but only when it
knew the opening price; deciding before the open without it, or entering at 10:15 after it, the edge was
gone (bt_after_open.py). A SELL LIMIT placed in NSE's pre-open order window (09:00-09:07) fills at the
opening (equilibrium) price only if that price is at or above the limit. So the learner's condition "short
this stock if it opens at least this high" becomes one order the trader places the night before or at 09:00,
with no 09:07 watching and no broker API.

Design fixed before any result was seen (12 Dec 2026):
  model     bt_learn ridge, retrained monthly on every earlier day since 2022, WITHOUT the Nifty opening
            gap (unknown when the order is placed); the stock's own opening move enters only through
            pre_sig, which is what the limit price conditions on
  orders    each day, the 5 candidates with the best prediction at an unchanged open (open = yesterday's
            close) whose break-even open lies within +-8%: SELL LIMIT at the lowest open where the model
            expects a profit after costs; if it expects a profit at any open, the limit is 8% below
            yesterday's close (fills at the open, like today's auction order)
  fill      only if the day's official open >= the limit, at the open; same stop and charges as live
  exits     X15 buy back at 15:15 (daily bars, 2023-2026); X10 buy back at 10:15 (hourly bars, 2024-2026)
  compare   today's frozen rule (auction market orders, 15:15 exit) on the same days
  scored    2023, 2024-25, Dec 2025-Dec 2026 separately; rupees as a real trader (sim_real_year.run)

    python scripts/bt_limit.py -> reports/bt_limit.json
"""
from __future__ import annotations

import json
import math
import statistics as st
import sys
from pathlib import Path

import numpy as np
from sklearn.linear_model import Ridge

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import bt_after_open as H  # noqa: E402
import bt_learn as L  # noqa: E402
from bt_learn import S, pool  # noqa: E402

GRID = np.arange(-0.08, 0.0801, 0.0005)  # log(open / prev close)
PRE_IDX, NGAP_IDX = 9, 1


def X_of(x, c, sectors, pre=None):
    v = L.feats(x, c, sectors)
    v[NGAP_IDX] = 0.0
    if pre is not None:
        v[PRE_IDX] = max(-5.0, min(5.0, pre))
    return v


def main():
    days, sigma, cache_of, sectors = L.load()
    order = sorted(days)
    months = sorted({d[:7] for d in order if d[:7] >= L.FIRST_MONTH})
    picks15, limits = {}, {}
    for m in months:
        past = [d for d in order if d[:7] < m]
        X = np.array([X_of(days[d], c, sectors) for d in past for c in days[d]["cands"]])
        y = np.array([L.target(c) for d in past for c in days[d]["cands"]])
        mu, sd = X.mean(0), X.std(0) + 1e-9
        model = Ridge(alpha=30.0).fit((X - mu) / sd, y)
        for d in (d for d in order if d[:7] == m):
            x = days[d]
            opts = []
            for c in x["cands"]:
                strict = c["pre"] - c["gsig"]          # move since the news up to yesterday's close
                sig = max(c["sig"], 0.003)
                pres = strict - GRID / sig            # a short: pre_sig falls as the open rises
                base = np.array(X_of(x, c, sectors, strict))
                M = np.repeat(base[None, :], len(GRID), 0)
                M[:, PRE_IDX] = np.clip(pres, -5, 5)
                p = model.predict((M - mu) / sd)
                ok = np.where(p > 0)[0]
                if not len(ok):
                    continue
                g_star = GRID[ok[0]]
                if not np.all(p[ok[0]:] > 0):         # profit region must be "opens high enough"
                    continue
                p0 = float(model.predict(((base - mu) / sd)[None, :])[0])
                opts.append((p0, g_star, c))
            opts.sort(key=lambda t: -t[0])
            chosen = opts[:pool.K_CAP]
            limits[d] = [(c["t"], float(g)) for _, g, c in chosen]
            # filled if the open gap >= limit gap; open gap = -gsig * sigma for a short
            picks15[d] = [c for _, g, c in chosen if (-c["gsig"] * c["sig"]) >= g - 1e-9]
        print(f"  {m}", flush=True)

    fz = L.picks_frozen(days, order)
    res = {}
    for per, (a, b) in L.PERIODS.items():
        din = [d for d in order if a <= d <= b]
        res[per] = {"X15_limit_learner": L.score(picks15, din, sigma, cache_of[din[0]]),
                    "F0_frozen": L.score(fz, din, sigma, cache_of[din[0]])}
        res[per]["X15_limit_learner"]["orders_placed"] = sum(len(limits.get(d, [])) for d in din)
        for k, v in res[per].items():
            print(per, k, json.dumps(v), flush=True)
    # X10: same fills, bought back at 10:15 (hourly bars: 2024 onwards)
    for per, (a, b) in (("2024", ("2024-01-01", "2024-12-31")), ("2025", ("2025-01-01", "2025-11-30")),
                        ("2026", ("2025-12-01", "2026-12-31"))):
        out = {}
        for lab, pk in (("X10_limit_learner", picks15), ("F0_frozen_exit_1015", fz)):
            v15, v10 = [], []
            for d in (d for d in order if a <= d <= b):
                r10, r15 = [], []
                for c in pk.get(d, []):
                    bb = H.bars(c["t"], d)
                    if not bb:
                        continue
                    o, ex = bb[0][1], bb[1][1] * (1 + H.EXIT_SLIP)
                    stop = o * (1 + max(2.5 * c["sig"], 0.01))
                    r10.append(-(stop * (1 + H.STOP_SLIP) / o - 1) - pool.COST if bb[0][2] >= stop
                               else -(ex / o - 1) - pool.COST)
                    r15.append(-c["r_oc"] - pool.COST)
                v10.append(st.mean(r10) if r10 else 0.0)
                v15.append(st.mean(r15) if r15 else 0.0)
            out[lab] = {"exit_1015_avg_day_pct": round(100 * st.mean(v10), 3), "t": L.tstat(v10),
                        "same_trades_exit_1515_avg_day_pct": round(100 * st.mean(v15), 3), "t_1515": L.tstat(v15)}
        res["exit_1015_" + per] = out
        print(per, "exit 10:15", json.dumps(out), flush=True)

    # one account, Jan 2023 -> Dec 2026, real-life rupees (15:15 exit)
    eq, chain = 15000.0, {}
    for lab, (a, b), cache in (("2023-25", ("2023-01-01", "2025-11-30"), "cache/bt2022"),
                               ("2026", ("2025-12-01", "2026-12-31"), "cache")):
        din = [d for d in order if a <= d <= b]
        S.PRICES, S.START_CAPITAL = ROOT / cache / "prices", eq
        r = S.run({d: picks15.get(d, []) for d in din}, sigma, True, False)
        eq = r["end_rs"]
        chain[lab] = {"end_rs": r["end_rs"], "max_dd_pct": r["max_drawdown_pct"], "trades": r["trades"],
                      "win_rate": r["win_rate"]}
    S.START_CAPITAL = 15000.0
    res["one_account_2023_2026"] = chain
    print("one account", json.dumps(chain))
    (ROOT / "reports" / "bt_limit.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
