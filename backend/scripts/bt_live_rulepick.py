"""Old-rule book: the fixed tested rule (FROZEN) vs the monthly re-picked grid rule that live used (pool.pick),
in the live replay (real fills, kill switch). Decides which one the live old-rule book should use."""
import sys
sys.path.insert(0, '/home/user/FIOS1/backend/scripts'); sys.path.insert(0, '/home/user/FIOS1/backend')
import bt_learn as L, bt_live_replay as R
from app.signals import limitlearn as LL, pool
days, sigma, cache_of, sectors = L.load()
fz = L.picks_frozen(days, sorted(days))
fro = {d: [{"c": c, "g": LL.GRID[0], "p0": 0} for c in fz[d]] for d in fz if d[:7] >= R.FIRST}
mon, rules = {}, {}
for d in sorted(days):
    if d[:7] < R.FIRST:
        continue
    m = d[:7]
    if m not in rules:
        rules[m] = pool.pick(days, m)["rule"]
    mon[d] = [{"c": c, "g": LL.GRID[0], "p0": 0} for c in pool._pick_day(days[d], rules[m], None)]
print("monthly rules used:", sorted({str(sorted(r.items())) for r in rules.values()})[:6])
for lev, cap in ((1.0, None), (2.0, 0.06), (3.0, 0.06)):
    for name, o in (("frozen", fro), ("monthly re-pick", mon)):
        r = R.simulate(o, days, sigma, cache_of, lev, "equal", cap)
        print(f"{name:16s} lev{lev} cap{cap}: end {r['end_rs']} dd {r['max_dd_pct']} up {r['months_up']} worst {r['worst_month_pct']} trades {r['trades']} years {r['by_year_pct']}")
