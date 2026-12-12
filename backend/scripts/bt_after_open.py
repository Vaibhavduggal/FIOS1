"""Trade AFTER the open: FIOS decides at 10:15 with the opening gap and the first hour known (analysis only).

Why: news->stock direction is right overall (bt diag: +0.075%/signal vs Nifty, t 7) but most of it is in the
overnight gap, which a pre-open short cannot earn; and the walk-forward learner's edge needed the open price,
which the live system does not have at 09:07. Deciding at 10:15 makes all of that known, at the cost of
missing the first hour.

Design fixed before any result was seen (12 Dec 2026), hourly Yahoo bars (cache/hourly, 2024-01 .. 2026-12):
  entry     short at the 10:15 bar's open (first hour done), SL-M stop max(2.5 sigma, 1%) above it checked on
            every later hourly high (0.1% slip), else bought back at the 15:15 bar's open; COST 0.136%
  A  learner (daily)   bt_learn ridge, trained monthly on every earlier day since 2022 (open->close target),
                       its prediction ranks the 10:15 trades; trade top 5 with prediction > 0
  B  learner (hourly)  ridge on the same inputs + the stock's and Nifty's first-hour move, target the
                       10:15->15:15 short result, trained monthly on every earlier day with hourly bars (from 2024)
  F  frozen rule       today's rule (filters + top 5 by velocity), entered at 10:15 instead of the auction
  scored    2024 (A, F only: B needs a year to learn), 2025, 2026 (Dec 2025 - Dec 2026); rupees: Rs15k, 3x,
            whole shares, NSE charges, kill switch (fewer than 9 wins in the last 20 trades), compounding

    python scripts/bt_after_open.py -> reports/bt_after_open.json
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

import bt_learn as L  # noqa: E402
from app.signals import playbook, pool  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

HOURLY = ROOT / "cache" / "hourly"
PERIODS = {"2024": ("2024-01-01", "2024-12-31"), "2025": ("2025-01-01", "2025-11-30"), "2026": ("2025-12-01", "2026-12-31")}
EXIT_SLIP, STOP_SLIP = 0.00047, 0.001
_h: dict[str, dict] = {}


def hourly(sym: str) -> dict:
    if sym not in _h:
        f = HOURLY / f"{sym.replace('^', '_')}.json"
        _h[sym] = json.loads(f.read_text()) if f.exists() else {}
    return _h[sym]


def bars(t: str, d: str):
    st_ = STOCK_BY_TICKER.get(t)
    b = hourly(st_.yahoo).get(d) if st_ else None
    if not b or len(b) < 6 or b[0][0] != "09:15" or b[1][0] != "10:15" or b[-1][0] != "15:15":
        return None
    return b


def trade(t: str, d: str, sig: float):
    """(short result 10:15 -> 15:15 after costs, stopped, entry price) or None without clean bars."""
    b = bars(t, d)
    if not b:
        return None
    entry = b[1][1]
    stop = entry * (1 + max(2.5 * sig, 0.01))
    for bar in b[1:-1]:
        if bar[2] >= stop:
            return -(stop * (1 + STOP_SLIP) / entry - 1) - pool.COST, True, entry
    ex = b[-1][1] * (1 + EXIT_SLIP)
    return -(ex / entry - 1) - pool.COST, False, entry


def first_hour(t: str, d: str):
    b = bars(t, d)
    return (b[1][1] / b[0][1] - 1) if b else None


def feats_b(x, c, sectors, d):
    s = -1.0  # shorts
    fh = first_hour(c["t"], d)
    nf = first_hour_nifty(d)
    return L.feats(x, c, sectors) + [s * (fh or 0.0) / max(c["sig"], 0.005), s * (nf or 0.0) * 100]


_nifty_fh: dict = {}


def first_hour_nifty(d):
    if d not in _nifty_fh:
        b = hourly("^NSEI").get(d)
        _nifty_fh[d] = (b[1][1] / b[0][1] - 1) if b and len(b) > 1 and b[1][0] == "10:15" else None
    return _nifty_fh[d]


def main():
    days, sigma, cache_of, sectors = L.load()
    order = sorted(days)
    # the 10:15 result of every candidate that has clean hourly bars
    res = {}
    for d in order:
        if d < "2024-01-01":
            continue
        for c in days[d]["cands"]:
            r = trade(c["t"], d, sigma.get((d, c["t"]), 0.02))
            if r:
                res[(d, c["t"])] = r
    print(f"{len(res)} candidates with hourly bars", flush=True)
    months = sorted({d[:7] for d in order if d >= "2024-01-01"})

    def fit(X, y):
        X, y = np.array(X), np.array(y)
        mu, sd = X.mean(0), X.std(0) + 1e-9
        return Ridge(alpha=30.0).fit((X - mu) / sd, y), mu, sd

    picks = {"A_learner_daily": {}, "B_learner_hourly": {}, "F_frozen_1015": {}}
    for m in months:
        past = [d for d in order if d[:7] < m]
        ma, mua, sda = fit([L.feats(days[d], c, sectors) for d in past for c in days[d]["cands"]],
                           [L.target(c) for d in past for c in days[d]["cands"]])
        hp = [(d, c) for d in past if d >= "2024-01-01" for c in days[d]["cands"] if (d, c["t"]) in res]
        mb = None
        if len({d[:7] for d, _ in hp}) >= 12:
            mb = fit([feats_b(days[d], c, sectors, d) for d, c in hp],
                     [max(-0.05, min(0.05, res[(d, c["t"])][0])) for d, c in hp])
        for d in (d for d in order if d[:7] == m):
            cs = [c for c in days[d]["cands"] if (d, c["t"]) in res]
            x = days[d]
            fz = [c for c in cs if L.rails_ok(x, c)] if pool._passes(x, L.FROZEN) else []
            picks["F_frozen_1015"][d] = sorted(fz, key=lambda c: -c["vel"])[:pool.K_CAP]
            if not cs:
                picks["A_learner_daily"][d] = picks["B_learner_hourly"][d] = []
                continue
            pa = ma.predict((np.array([L.feats(x, c, sectors) for c in cs]) - mua) / sda)
            picks["A_learner_daily"][d] = [c for p, c in sorted(zip(pa, cs), key=lambda t: -t[0]) if p > 0][:pool.K_CAP]
            if mb:
                pb = mb[0].predict((np.array([feats_b(x, c, sectors, d) for c in cs]) - mb[1]) / mb[2])
                picks["B_learner_hourly"][d] = [c for p, c in sorted(zip(pb, cs), key=lambda t: -t[0]) if p > 0][:pool.K_CAP]
        print(f"  {m} done", flush=True)

    def day_ret(d, sel):
        return st.mean(res[(d, c["t"])][0] for c in sel) if sel else 0.0

    def rupees(p, ds, lev=3.0, worse=0.0):
        eq, peak, dd, wins = 15000.0, 15000.0, 0.0, []
        for d in ds:
            sel = p.get(d) or []
            kill = len(wins) >= 20 and sum(wins[-20:]) < 9
            n = len(sel)
            pnl = 0.0
            for c in sel:
                r, _, entry = res[(d, c["t"])]
                r -= worse
                wins.append(r > 0.00106 - pool.COST)  # paper win after charges, as the ledger
                qty = int(eq * lev * 0.95 / n // entry)
                if qty < 1 or kill:
                    continue
                gross = qty * entry * (r + pool.COST)
                pnl += gross - playbook.charges(qty * entry)
            eq += pnl
            peak = max(peak, eq)
            dd = max(dd, 1 - eq / peak)
        return round(eq), round(100 * dd, 1)

    out = {}
    for per, (a, b) in PERIODS.items():
        ds = [d for d in order if a <= d <= b]
        out[per] = {}
        for k, p in picks.items():
            if k.startswith("B") and per == "2024":
                continue
            v = [day_ret(d, p.get(d) or []) for d in ds]
            tr = [x for x in v if x]
            out[per][k] = {"avg_day_pct": round(100 * st.mean(v), 3), "t": L.tstat(v), "traded_days": len(tr),
                           "win_days": round(sum(x > 0 for x in tr) / len(tr), 3) if tr else None,
                           "end_rs_3x": rupees(p, ds), "end_rs_2x": rupees(p, ds, 2.0),
                           "end_rs_3x_fills_0.1pct_worse": rupees(p, ds, 3.0, 0.001)}
            print(per, k, json.dumps(out[per][k]), flush=True)
    allds = [d for d in order if "2025-01-01" <= d]
    out["2025-2026 one account"] = {k: {"3x": rupees(p, allds), "2x": rupees(p, allds, 2.0),
                                        "3x worse fills": rupees(p, allds, 3.0, 0.001)} for k, p in picks.items()}
    print(json.dumps(out["2025-2026 one account"]))
    (ROOT / "reports" / "bt_after_open.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
