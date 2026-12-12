"""
Deep dive into the live strategy (split + half size on downtrend shorts): where does the money come from and
where does it leak? Jul 2022 - Dec 2026, fresh Rs15,000, the live account rules (scripts/bt_fullfeed.sim),
with every trade logged.

Usage: python scripts/bt_deepdive.py   (writes reports/bt_deepdive.json)
"""

from __future__ import annotations

import json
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

SPAN = ("2022-07", "2026-12")


def sim_log(books, lev=2.0, month_cap=0.06, stop_k=2.5, first=SPAN[0], last=SPAN[1]):
    """FF.sim with a per-trade and per-day log."""
    shares = {b: 1 / len(books) for b in books}
    eq = 15000.0
    wins = {b: [] for b in books}
    m_cur, m_start, m_stop = None, eq, False
    trades, daylog = [], []
    for d in sorted({d for b in books.values() for d in b if first <= d[:7] <= last}):
        if d[:7] != m_cur:
            m_cur, m_start, m_stop = d[:7], eq, False
        pnl, used, placed, filled_n = 0.0, 0.0, 0, 0
        for b, orders in books.items():
            day = orders.get(d, [])
            kill = len(wins[b]) >= 20 and sum(wins[b][-20:]) < 9
            for o in day:
                m, side = o["m"], o["side"]
                op, hi, lo, cl = m["o"], m["h"], m["l"], m["c"]
                placed += 1
                if o["lim"] and ((side < 0 and op < o["lim"] - 1e-9) or (side > 0 and op > o["lim"] + 1e-9)):
                    continue
                filled_n += 1
                sp = max(stop_k * m["sig"], 0.01)
                stop = op * (1 - side * sp)
                stopped = (side < 0 and hi >= stop) or (side > 0 and lo <= stop)
                ex = stop * (1 - side * R.STOP_SLIP) if stopped else cl - side * R.EXIT_1515 * op
                wins[b].append(side * (ex - op) / op > 0.00106)
                if kill or m_stop:
                    continue
                qty = int(eq * lev * 0.95 * shares[b] * o.get("w", 1.0) / len(day) // m["pc"])
                if qty < 1:
                    continue
                gross = side * qty * (ex - op)
                ch = playbook.charges(qty * op)
                pnl += gross - ch
                used += qty * op
                trades.append({"d": d, "book": b, "t": o["t"], "w": o.get("w", 1.0), "val": qty * op, "gross": gross,
                               "ch": ch, "stopped": stopped, "ret": side * (ex - op) / op, "lim": bool(o["lim"]),
                               "oc": side * (cl - op) / op, "eq": eq})
        daylog.append({"d": d, "eq": eq, "pnl": pnl, "used": used / (eq * lev), "placed": placed, "filled": filled_n,
                       "m_stop": m_stop})
        eq += pnl
        if eq < m_start * (1 - month_cap):
            m_stop = True
    return trades, daylog, eq


def main():
    days, sigma, cache_of, sectors = L.load()
    M.SECT[:] = sectors
    FF.SIG.update(sigma)
    od = M.orders(days, cache_of, sigma, FF.Globals())
    live = M.weighted(od, SPAN, lambda o: 0.5 if o["f"]["trend_dn"] > 0 else 1.0)
    trades, daylog, end = sim_log(live)
    all_days = sorted(days)
    trade_days = [x for x in all_days if SPAN[0] <= x[:7] <= SPAN[1]]
    out = {"end_rs": round(end)}
    g = sum(t["gross"] for t in trades); ch = sum(t["ch"] for t in trades)
    out["gross_rs"], out["charges_rs"] = round(g), round(ch)
    out["capital_use"] = {"market_days": len(trade_days), "days_with_orders": sum(1 for x in daylog if x["placed"]),
                          "days_with_a_trade": sum(1 for x in daylog if x["used"] > 0),
                          "avg_buying_power_used_pct": round(100 * float(np.mean([x["used"] for x in daylog])), 1),
                          "avg_on_trade_days_pct": round(100 * float(np.mean([x["used"] for x in daylog if x["used"] > 0])), 1),
                          "days_month_stopped": sum(1 for x in daylog if x["m_stop"])}
    st = [t for t in trades if t["stopped"]]; ns = [t for t in trades if not t["stopped"]]
    out["exits"] = {"stopped": len(st), "stopped_rs": round(sum(t["gross"] for t in st)),
                    "held_to_1515": len(ns), "held_rs": round(sum(t["gross"] for t in ns)),
                    "stopped_then_would_have_closed_rs": round(sum(t["oc"] * t["val"] for t in st))}
    by = defaultdict(lambda: [0, 0.0, 0.0])
    for t in trades:
        for k in (f"book:{t['book']}", f"order:{'limit' if t['lim'] else 'market'}", f"year:{t['d'][:4]}",
                  f"size:{'half' if t['w'] < 1 else 'full'}"):
            by[k][0] += 1; by[k][1] += t["gross"] - t["ch"]; by[k][2] += t["ret"]
    out["by"] = {k: {"trades": n, "net_rs": round(p), "avg_ret_pct": round(100 * r / n, 3)} for k, (n, p, r) in sorted(by.items())}
    # how fast does a winning day go? distribution of per-trade returns
    r = np.array([t["ret"] for t in trades])
    out["per_trade"] = {"n": len(r), "win_rate": round(float((r > 0.00106).mean()), 3), "avg_pct": round(100 * float(r.mean()), 3),
                        "avg_win_pct": round(100 * float(r[r > 0].mean()), 3), "avg_loss_pct": round(100 * float(r[r <= 0].mean()), 3),
                        "cost_pct": 0.106}
    print(json.dumps(out, indent=1))
    (FF.ROOT / "reports" / "bt_deepdive.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
