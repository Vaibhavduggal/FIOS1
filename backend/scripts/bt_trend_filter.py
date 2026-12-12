"""Idea from github.com/heysanjeevv/market-lab (trade only in the stock's own trend): does the stock's daily trend
(close vs EMA20 vs EMA50 at yesterday's close) change FIOS's SELL 1D results? Result: reports/bt_trend_filter.txt."""
import sys, math, statistics as st
sys.path.insert(0, '/home/user/FIOS1/backend/scripts'); sys.path.insert(0, '/home/user/FIOS1/backend')
import bt_learn as L, bt_live_replay as R, bt_live_split as SP
from app.signals import pool
days, sigma, cache_of, sectors = L.load()
ema_cache = {}
def trend(d, t):
    px = R.prices(cache_of[d], t)
    k = (cache_of[d], t)
    if k not in ema_cache:
        ds = sorted(px); e20 = e50 = None; out = {}
        for x in ds:
            c = px[x][3]
            out[x] = (c, e20, e50)  # state BEFORE today's close is folded in = known at yesterday close for next day
            e20 = c if e20 is None else e20 + 2/21*(c-e20); e50 = c if e50 is None else e50 + 2/51*(c-e50)
        ema_cache[k] = (ds, out)
    ds, out = ema_cache[k]
    if d not in out: return None
    i = ds.index(d)
    if i < 60: return None
    pc = px[ds[i-1]][3]; _, e20, e50 = out[d]   # emas through yesterday's close
    return "down" if pc < e20 < e50 else "up" if pc > e20 > e50 else "flat"
rb = SP.rule_book(days); lb = R.replay(days, sectors)
def stats(name, orders):
    g = {}
    for d, os_ in orders.items():
        for o in os_:
            c = o["c"]; tr = trend(d, c["t"])
            if tr is None: continue
            g.setdefault(tr, []).append(-c["r_oc"] - pool.COST)
    for k in ("down", "flat", "up"):
        v = g.get(k, [])
        if v: print(f"{name:8s} stock trend {k:4s}: n {len(v):5d}  avg {100*st.mean(v):+.3f}%/trade  t {st.mean(v)/st.stdev(v)*math.sqrt(len(v)):+.2f}")
stats("rule", rb); stats("learner", lb)
allc = {d: [{"c": c} for c in days[d]["cands"]] for d in days if d[:7] >= R.FIRST}
stats("all SELL", allc)
print("--- by year, all SELL calls: downtrend vs the rest")
by = {}
for d, os_ in allc.items():
    for o in os_:
        tr = trend(d, o["c"]["t"])
        if tr: by.setdefault((d[:4], tr == "down"), []).append(-o["c"]["r_oc"] - pool.COST)
for y in sorted({k[0] for k in by}):
    a, b = by.get((y, True), []), by.get((y, False), [])
    print(y, f"down {100*st.mean(a):+.3f}% (n {len(a)})  rest {100*st.mean(b):+.3f}% (n {len(b)})")
print("--- split replay without shorts on stocks in a downtrend")
nod = lambda B: {d: [o for o in v if trend(d, o["c"]["t"]) != "down"] for d, v in B.items()}
for name, books in (("as live", {"rule": rb, "learner": lb}), ("skip downtrend", {"rule": nod(rb), "learner": nod(lb)})):
    for worse in (0.0, 0.001):
        r = SP.split(books, days, sigma, cache_of, 2.0, 0.06, worse)
        print(f"{name:15s} worse {worse}: end {r['end_rs']} dd {r['max_dd_pct']} up {r['months_up']} med {r['median_month_pct']} worst {r['worst_month_pct']} {r['by_year_pct']}")
