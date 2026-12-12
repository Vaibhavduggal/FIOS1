"""
Put the idle money to work. The live strategy (split + half size on downtrend shorts) trades only ~30% of its
buying power (scripts/bt_deepdive.py): the old-rule book has no pick on most days and leaves its half unused
(36.6%), limit orders that don't fill leave their slice unused (16.3%), the kill switch puts a book on paper (8.9%).

Fixes, fixed before any result was seen:
  E1 when one book has no order today, the other book gets the whole buying power
  E2 size limit orders up by the book's recent fill rate (last 100 limit orders placed, known before today),
     at most x1.5, so the money expected to be filled matches the plan (MIS margin at the broker is ~5x, so
     the larger open orders are accepted; on a day when everything fills, exposure is up to 1.5x the plan)
  E3 kill switch off
  E4 kill switch looser (paper only under 7 wins in the last 20, instead of 9)
  REF the same strategy at 3x leverage (to show whether a fix is better than simply taking more risk)
Choose on Jul 2022 - Dec 2024: a fix passes if it ends higher, its return per unit of worst fall
(CAGR / max DD) is not lower, its worst fall stays under 25%, it still ends higher with fills 0.1% worse, and it
ends higher in both Jul 2022 - Dec 2023 and 2024. Passing fixes are combined (the combination must pass too,
else the best single one), frozen, and run ONCE on Jan 2025 - today against the live strategy.
"""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict, deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_fullfeed as FF  # noqa: E402
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_meta as M  # noqa: E402
from app.signals import playbook  # noqa: E402

DEV = ("2022-07", "2024-12")
HALVES = (("2022-07", "2023-12"), ("2024-01", "2024-12"))
TEST = ("2025-01", "2026-12")


def sim(books, first, last, lev=2.0, worse=0.0, realloc=False, fill_scale=False, kill=9, month_cap=0.06, stop_k=2.5):
    eq = peak = 15000.0
    max_dd, months = 0.0, defaultdict(float)
    wins = {b: [] for b in books}
    fills = {b: deque(maxlen=100) for b in books}
    m_cur, m_start, m_stop = None, eq, False
    trades = won = 0
    used_sum = n_days = 0
    for d in sorted({d for b in books.values() for d in b if first <= d[:7] <= last}):
        if d[:7] != m_cur:
            m_cur, m_start, m_stop = d[:7], eq, False
        active = [b for b in books if books[b].get(d)]
        pnl = used = 0.0
        for b in books:
            day = books[b].get(d, [])
            if not day:
                continue
            share = 1.0 / (len(active) if realloc else len(books))
            killed = kill is not None and len(wins[b]) >= 20 and sum(wins[b][-20:]) < kill
            fr = (sum(fills[b]) / len(fills[b])) if len(fills[b]) >= 30 else 1.0
            scale = min(1.5, 1.0 / max(fr, 1e-6)) if fill_scale else 1.0
            for o in day:
                m, side = o["m"], o["side"]
                op, hi, lo, cl = m["o"], m["h"], m["l"], m["c"]
                if o["lim"]:
                    hit = not ((side < 0 and op < o["lim"] - 1e-9) or (side > 0 and op > o["lim"] + 1e-9))
                    fills[b].append(1 if hit else 0)
                    if not hit:
                        continue
                sp = max(stop_k * m["sig"], 0.01)
                stop = op * (1 - side * sp)
                if (side < 0 and hi >= stop) or (side > 0 and lo <= stop):
                    ex = stop * (1 - side * (R.STOP_SLIP + worse))
                else:
                    ex = cl - side * (R.EXIT_1515 + worse) * op
                wins[b].append(side * (ex - op) / op > 0.00106)
                if killed or m_stop:
                    continue
                w = o.get("w", 1.0) * (scale if o["lim"] else 1.0)
                qty = int(eq * lev * 0.95 * share * w / len(day) // m["pc"])
                if qty < 1:
                    continue
                p = side * qty * (ex - op) - playbook.charges(qty * op)
                pnl += p
                used += qty * op
                trades += 1
                won += p > 0
        used_sum += used / (eq * lev); n_days += 1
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
    yrs = len(mv) / 12
    cagr = (eq / 15000) ** (1 / yrs) - 1 if eq > 0 else -1
    return {"end_rs": round(eq), "max_dd_pct": round(100 * max_dd, 1), "cagr_pct": round(100 * cagr, 1),
            "ret_per_dd": round(100 * cagr / max(100 * max_dd, 0.1), 2), "buying_power_used_pct": round(100 * used_sum / max(n_days, 1), 1),
            "months_up": round(sum(x > 0 for x in mv) / len(mv), 2), "worst_month_pct": round(100 * min(mv), 1),
            "trades": trades, "win_rate": round(won / max(1, trades), 3),
            "by_year_pct": {y: round(100 * (math.prod(1 + v for mo, v in mret.items() if mo[:4] == y) - 1), 1)
                            for y in sorted({mo[:4] for mo in mret})}}


def fmt(r):
    return (f"end {r['end_rs']:>6} dd {r['max_dd_pct']:>5} cagr {r['cagr_pct']:>5}% ret/dd {r['ret_per_dd']:>5} used {r['buying_power_used_pct']:>4}% "
            f"up {r['months_up']} worst {r['worst_month_pct']:>5} trades {r['trades']:>4} {r['by_year_pct']}")


def main():
    days, sigma, cache_of, sectors = L.load()
    M.SECT[:] = sectors
    FF.SIG.update(sigma)
    od = M.orders(days, cache_of, sigma, FF.Globals())
    books = M.weighted(od, ("2022-07", "2026-12"), lambda o: 0.5 if o["f"]["trend_dn"] > 0 else 1.0)
    fixes = {"E1 idle book's money to the other book": dict(realloc=True),
             "E2 size limit orders by fill rate": dict(fill_scale=True),
             "E3 kill switch off": dict(kill=None),
             "E4 kill switch looser (7 of 20)": dict(kill=7),
             "REF 3x leverage": dict(lev=3.0)}

    def ev(kw):
        return {"dev": sim(books, *DEV, **kw), "dev_worse": sim(books, *DEV, worse=0.001, **kw),
                "h1": sim(books, *HALVES[0], **kw), "h2": sim(books, *HALVES[1], **kw)}

    def ok(e, b):
        return (e["dev"]["end_rs"] > b["dev"]["end_rs"] and e["dev"]["ret_per_dd"] >= b["dev"]["ret_per_dd"]
                and e["dev"]["max_dd_pct"] < 25 and e["dev_worse"]["end_rs"] > b["dev_worse"]["end_rs"]
                and e["h1"]["end_rs"] > b["h1"]["end_rs"] and e["h2"]["end_rs"] > b["h2"]["end_rs"])

    def line(n, e):
        return (f"{n:40s} {fmt(e['dev'])}\n{'':40s} worse fills {e['dev_worse']['end_rs']:>6} | Jul22-Dec23 {e['h1']['end_rs']:>6} | 2024 {e['h2']['end_rs']:>6}")

    base = ev({})
    print(line("LIVE now", base), flush=True)
    out = {"live": base, "fixes": {}}
    passed = []
    for n, kw in fixes.items():
        e = ev(kw)
        good = ok(e, base) and not n.startswith("REF")
        out["fixes"][n] = {**e, "passed": good}
        print(line(n, e) + ("   PASSED" if good else ""), flush=True)
        if good:
            passed.append(n)
    if "E3 kill switch off" in passed and "E4 kill switch looser (7 of 20)" in passed:
        drop = min(("E3 kill switch off", "E4 kill switch looser (7 of 20)"), key=lambda n: out["fixes"][n]["dev"]["end_rs"])
        passed.remove(drop)
    kw = {}
    for n in passed:
        kw.update(fixes[n])
    if len(passed) > 1:
        e = ev(kw)
        print(line("COMBINED " + " + ".join(n[:2] for n in passed), e), flush=True)
        out["combined"] = e
        if not ok(e, base):
            best = max(passed, key=lambda n: out["fixes"][n]["dev"]["end_rs"])
            passed, kw = [best], dict(fixes[best])
    out["frozen"] = passed or ["nothing passed"]
    print("FROZEN:", out["frozen"], kw, flush=True)
    test = {}
    for name, k in (("live now", {}), ("with fixes", kw), ("REF 3x leverage", {"lev": 3.0})):
        for w in (0.0, 0.001):
            r = sim(books, *TEST, worse=w, **k)
            test[f"{name} | worse {w}"] = r
            print(f"TEST 2025-26 {name:16s} worse {w:<5} {fmt(r)}", flush=True)
    out["test_2025_26"] = test
    (FF.ROOT / "reports" / "bt_capital.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
