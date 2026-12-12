"""
Exit early. On Jan 2024 - Jun 2025, FIOS's shorts earn their whole edge in the first hour (avg short return
+0.212% by 10:15, +0.215% at 15:15; self-learning book +0.222% by 10:15 then flat; old-rule book +0.143% by 10:15
then gives part back), so holding to 15:15 adds risk but no profit. Tested with Yahoo hourly bars (from Dec 2023).

Candidates, fixed before the simulation was run:
  X1 buy back at 10:15 (end of the first hour), market order
  X2 buy back at 11:15
  each with the SL-M stop checked on the hourly highs of the bars actually held; the same live account rules
  otherwise (2x, split, half size on downtrend shorts, per-book kill switch, -6% month stop, charges, 0.047%
  exit cost as at 15:15).
  L3 the chosen exit at 3x leverage, only if its worst fall at 3x on the choosing period is no higher than the
     live strategy's at 2x (same risk, more money).
Choose on Jan 2024 - Jun 2025 (end higher, worst fall not higher (+1), still higher with fills 0.1% worse, higher
in both halves); run ONCE on Jul 2025 - Dec 2026.
"""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_fullfeed as FF  # noqa: E402
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_meta as M  # noqa: E402
from app.signals import playbook  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

H60 = FF.ROOT / "cache" / "qlib" / "h60"
DEV = ("2024-01", "2025-06")
HALVES = (("2024-01", "2024-09"), ("2024-10", "2025-06"))
TEST = ("2025-07", "2026-12")
HOURS = ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]
_h: dict = {}


def bars(t, d):
    if t not in _h:
        f = H60 / f"{STOCK_BY_TICKER[t].yahoo}.json"
        _h[t] = json.loads(f.read_text()) if f.exists() else {}
    b = _h[t].get(d)
    return b if b and b[0][0] == "09:15" else None


def sim(books, first, last, exit_at="15:15", lev=2.0, worse=0.0, month_cap=0.06, kill=9, stop_k=2.5, stats=None):
    """exit_at: the hourly bar after which the position is bought back ("15:15" = hold to 15:15 as live)."""
    eq = peak = 15000.0
    max_dd, months = 0.0, defaultdict(float)
    wins = {b: [] for b in books}
    m_cur, m_start, m_stop = None, eq, False
    trades = won = nohour = 0
    rets = []
    n_hold = HOURS.index(exit_at) + 1 if exit_at != "15:15" else None
    for d in sorted({d for b in books.values() for d in b if first <= d[:7] <= last}):
        if d[:7] != m_cur:
            m_cur, m_start, m_stop = d[:7], eq, False
        pnl = 0.0
        for b, orders in books.items():
            day = orders.get(d, [])
            killed = kill is not None and len(wins[b]) >= 20 and sum(wins[b][-20:]) < kill
            for o in day:
                m, side = o["m"], o["side"]
                op, hi, lo, cl = m["o"], m["h"], m["l"], m["c"]
                if o["lim"] and ((side < 0 and op < o["lim"] - 1e-9) or (side > 0 and op > o["lim"] + 1e-9)):
                    continue
                sp = max(stop_k * m["sig"], 0.01)
                stop = op * (1 - side * sp)
                if n_hold is None:
                    hh, ll, last_c = hi, lo, cl
                else:
                    hb = bars(o["t"], d)
                    if hb is None:
                        nohour += 1
                        hh, ll, last_c = hi, lo, cl          # no hourly data: as live
                    else:
                        held = [x for x in hb if x[0] in HOURS[:n_hold]]
                        hh, ll, last_c = max(x[2] for x in held), min(x[3] for x in held), held[-1][4]
                if (side < 0 and hh >= stop) or (side > 0 and ll <= stop):
                    ex = stop * (1 - side * (R.STOP_SLIP + worse))
                else:
                    ex = last_c - side * (R.EXIT_1515 + worse) * op
                r = side * (ex - op) / op
                wins[b].append(r > 0.00106)
                if killed or m_stop:
                    continue
                qty = int(eq * lev * 0.95 * 0.5 * o.get("w", 1.0) / len(day) // m["pc"])
                if qty < 1:
                    continue
                p = side * qty * (ex - op) - playbook.charges(qty * op)
                pnl += p
                trades += 1
                won += p > 0
                rets.append(r)
        eq += pnl
        months[d[:7]] += pnl
        if month_cap is not None and eq < m_start * (1 - month_cap):
            m_stop = True
        peak = max(peak, eq)
        max_dd = max(max_dd, 1 - eq / peak)
    e, mret = 15000.0, {}
    for mo in sorted(months):
        mret[mo] = months[mo] / e
        e += months[mo]
    mv = list(mret.values())
    return {"end_rs": round(eq), "max_dd_pct": round(100 * max_dd, 1), "months_up": round(sum(x > 0 for x in mv) / len(mv), 2),
            "median_month_pct": round(100 * sorted(mv)[len(mv) // 2], 2), "worst_month_pct": round(100 * min(mv), 1),
            "trades": trades, "win_rate": round(won / max(1, trades), 3),
            "avg_trade_pct": round(100 * float(np.mean(rets)), 3) if rets else None,
            "sd_trade_pct": round(100 * float(np.std(rets)), 3) if rets else None, "no_hourly_data": nohour,
            "by_year_pct": {y: round(100 * (math.prod(1 + v for mo, v in mret.items() if mo[:4] == y) - 1), 1)
                            for y in sorted({mo[:4] for mo in mret})}}


def fmt(r):
    return (f"end {r['end_rs']:>6} dd {r['max_dd_pct']:>5} up {r['months_up']} med {r['median_month_pct']:>5} worst {r['worst_month_pct']:>5} "
            f"trades {r['trades']:>4} win {r['win_rate']} trade avg {r['avg_trade_pct']}% sd {r['sd_trade_pct']}% {r['by_year_pct']}")


def main():
    days, sigma, cache_of, sectors = L.load()
    M.SECT[:] = sectors
    FF.SIG.update(sigma)
    od = M.orders(days, cache_of, sigma, FF.Globals())
    books = M.weighted(od, ("2024-01", "2026-12"), lambda o: 0.5 if o["f"]["trend_dn"] > 0 else 1.0)

    def ev(**kw):
        return {"dev": sim(books, *DEV, **kw), "dev_worse": sim(books, *DEV, worse=0.001, **kw),
                "h1": sim(books, *HALVES[0], **kw), "h2": sim(books, *HALVES[1], **kw)}

    def ok(e, b):
        return (e["dev"]["end_rs"] > b["dev"]["end_rs"] and e["dev"]["max_dd_pct"] <= b["dev"]["max_dd_pct"] + 1
                and e["dev_worse"]["end_rs"] > b["dev_worse"]["end_rs"] and e["h1"]["end_rs"] > b["h1"]["end_rs"]
                and e["h2"]["end_rs"] > b["h2"]["end_rs"])

    def line(n, e):
        return (f"{n:30s} {fmt(e['dev'])}\n{'':30s} worse fills {e['dev_worse']['end_rs']:>6} | halves {e['h1']['end_rs']:>6} {e['h2']['end_rs']:>6}")

    base = ev()
    print(line("LIVE now (hold to 15:15)", base), flush=True)
    out = {"live": base, "cands": {}}
    for n, x in (("X1 exit 10:15", "10:15"), ("X2 exit 11:15", "11:15")):
        e = ev(exit_at=x)
        out["cands"][n] = {**e, "passed": ok(e, base)}
        print(line(n, e) + ("   PASSED" if ok(e, base) else ""), flush=True)
    passed = [n for n in out["cands"] if out["cands"][n]["passed"]]
    chosen = max(passed, key=lambda n: out["cands"][n]["dev"]["end_rs"]) if passed else None
    kw = {"exit_at": chosen.split()[-1]} if chosen else {}
    if chosen:
        e3 = ev(lev=3.0, **kw)
        ok3 = e3["dev"]["max_dd_pct"] <= base["dev"]["max_dd_pct"] and e3["dev_worse"]["end_rs"] > base["dev_worse"]["end_rs"]
        out["L3"] = {**e3, "passed": ok3}
        print(line(f"L3 {chosen} at 3x", e3) + ("   PASSED" if ok3 else ""), flush=True)
        if ok3:
            kw["lev"] = 3.0
    out["frozen"] = kw or "nothing passed"
    print("FROZEN:", out["frozen"], flush=True)
    test = {}
    variants = [("live now", {})] + ([("new", kw)] if kw else [])
    for name, k in variants:
        for w in (0.0, 0.001):
            r = sim(books, *TEST, worse=w, **k)
            test[f"{name} | worse {w}"] = r
            print(f"TEST Jul25-Dec26 {name:9s} worse {w:<5} {fmt(r)}", flush=True)
    out["test"] = test
    (FF.ROOT / "reports" / "bt_early_exit.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
