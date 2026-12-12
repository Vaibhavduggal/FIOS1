"""Compare live learner vs old frozen rule vs mixes in the live replay (run after bt_live_replay)."""
import sys, json
sys.path.insert(0,'/home/user/FIOS1/backend/scripts'); sys.path.insert(0,'/home/user/FIOS1/backend')
import bt_learn as L, bt_live_replay as R
from app.signals import limitlearn as LL
days, sigma, cache_of, sectors = L.load()
fz = L.picks_frozen(days, sorted(days))
fro = {d: [{"c": c, "g": LL.GRID[0], "p0": 0} for c in fz[d]] for d in fz if d[:7] >= R.FIRST}
lo = R.replay(days, sectors)
okday = {d for d, v in fz.items() if v}
A = {d: v for d, v in lo.items() if d in okday}
def show(name, o, lev, cap=None):
    r = R.simulate(o, days, sigma, cache_of, lev, "equal", cap)
    y = r["by_year_pct"]
    print(f"{name:34s} lev{lev} cap{cap}: end {r['end_rs']} dd {r['max_dd_pct']} up {r['months_up']} med {r['median_month_pct']} worst {r['worst_month_pct']} trades {r['trades']} years {y}")
for lev in (1.0, 2.0, 3.0):
    for cap in (None, 0.06):
        show("frozen", fro, lev, cap); show("learner", lo, lev, cap); show("learner on old-filter days", A, lev, cap)
r = R.simulate(fro, days, sigma, cache_of, 2.0, "equal", None, 0.001); print("frozen 2x worse fills", r["end_rs"], r["max_dd_pct"])
r = R.simulate(A, days, sigma, cache_of, 2.0, "equal", None, 0.001); print("A 2x worse fills", r["end_rs"], r["max_dd_pct"])
