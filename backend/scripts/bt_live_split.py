"""Live split: half the account on the old rule (as live: monthly re-picked grid rule, pool.pick), half on the
self-learning limit model, each book with its own kill switch, one month stop on the whole account.
Daily equity, real limit fills, charges (bt_live_replay.simulate per book, combined day by day)."""
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
from app.signals import limitlearn as LL, playbook, pool  # noqa: E402


def rule_book(days):
    out, rules = {}, {}
    for d in sorted(days):
        if d[:7] < R.FIRST:
            continue
        if d[:7] not in rules:
            rules[d[:7]] = pool.pick(days, d[:7])["rule"]
        out[d] = [{"c": c, "g": LL.GRID[0], "p0": 0} for c in pool._pick_day(days[d], rules[d[:7]], None)]
    return out


def book_day(o_list, d, sigma, cache_of, worse):
    """[(c, pc, op, exit, stopped, filled)] for each order placed on day d."""
    res = []
    for o in o_list:
        c = o["c"]
        px = R.prices(cache_of[d], c["t"])
        ds = sorted(px)
        if d not in px or ds.index(d) == 0:
            continue
        pc = px[ds[ds.index(d) - 1]][3]
        lim = 0.0 if o["g"] <= LL.GRID[0] + 1e-9 else LL.tick_up(pc * math.exp(o["g"]))
        op, hi, lo, cl = px[d]
        if op < lim - 1e-9:
            res.append((c, pc, op, None, False, False))
            continue
        sp = max(2.5 * sigma.get((d, c["t"]), 0.02), 0.01)
        stop = op * (1 + sp)
        if hi >= stop:
            res.append((c, pc, op, stop * (1 + R.STOP_SLIP + worse), True, True))
        else:
            res.append((c, pc, op, cl + (R.EXIT_1515 + worse) * op, False, True))
    return res


def split(books, days, sigma, cache_of, lev=2.0, month_cap=0.06, worse=0.0, shares=None):
    shares = shares or {b: 1 / len(books) for b in books}
    eq = peak = 15000.0
    max_dd, months = 0.0, defaultdict(float)
    wins = {b: [] for b in books}
    m_cur, m_start, m_stop = None, eq, False
    trades = won = 0
    for d in sorted(set().union(*[set(o) for o in books.values()])):
        if d[:7] != m_cur:
            m_cur, m_start, m_stop = d[:7], eq, False
        pnl = 0.0
        for b, orders in books.items():
            res = book_day(orders.get(d, []), d, sigma, cache_of, worse)
            kill = len(wins[b]) >= 20 and sum(wins[b][-20:]) < 9
            n = len(orders.get(d, []))
            for c, pc, op, ex, stopped, filled in res:
                if not filled:
                    continue
                wins[b].append((op - ex) / op > 0.00106)
                if kill or m_stop:
                    continue
                qty = int(eq * lev * 0.95 * shares[b] / n // pc)
                if qty < 1:
                    continue
                p = qty * (op - ex) - playbook.charges(qty * op)
                pnl += p
                trades += 1
                won += p > 0
        eq += pnl
        months[d[:7]] += pnl
        if month_cap is not None and eq < m_start * (1 - month_cap):
            m_stop = True
        peak = max(peak, eq)
        max_dd = max(max_dd, 1 - eq / peak)
    e, mret = 15000.0, {}
    for m in sorted(months):
        mret[m] = months[m] / e
        e += months[m]
    mv = list(mret.values())
    return {"end_rs": round(eq), "max_dd_pct": round(100 * max_dd, 1), "months_up": round(sum(x > 0 for x in mv) / len(mv), 2),
            "median_month_pct": round(100 * sorted(mv)[len(mv) // 2], 2), "worst_month_pct": round(100 * min(mv), 1),
            "best_month_pct": round(100 * max(mv), 1), "trades": trades, "win_rate": round(won / max(1, trades), 3),
            "by_year_pct": {y: round(100 * (math.prod(1 + v for m, v in mret.items() if m[:4] == y) - 1), 1)
                            for y in sorted({m[:4] for m in mret})}, "_months": {m: round(100 * v, 2) for m, v in mret.items()}}


def main():
    days, sigma, cache_of, sectors = L.load()
    rb, lb = rule_book(days), R.replay(days, sectors)
    out = {}
    for name, books in (("old rule only", {"rule": rb}), ("learner only", {"learner": lb}),
                        ("50/50 split", {"rule": rb, "learner": lb})):
        for lev, cap, worse in ((1.0, None, 0.0), (1.0, 0.06, 0.0), (2.0, None, 0.0), (2.0, 0.06, 0.0), (3.0, 0.06, 0.0),
                                (2.0, 0.06, 0.001)):
            r = split(books, days, sigma, cache_of, lev, cap, worse)
            k = f"{name} | {lev:.0f}x | month stop {cap} | fills worse {worse}"
            out[k] = r
            print(f"{k:62s} end {r['end_rs']:>6} dd {r['max_dd_pct']:>5} up {r['months_up']} med {r['median_month_pct']:>6} "
                  f"worst {r['worst_month_pct']:>6} best {r['best_month_pct']:>5} trades {r['trades']} {r['by_year_pct']}", flush=True)
    (Path(__file__).resolve().parent.parent / "reports" / "bt_live_split.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
