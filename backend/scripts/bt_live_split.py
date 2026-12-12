"""50/50 capital split between the old frozen rule and the live learner (monthly equity)."""
import sys
sys.path.insert(0,'/home/user/FIOS1/backend/scripts'); sys.path.insert(0,'/home/user/FIOS1/backend')
import bt_learn as L, bt_live_replay as R
from app.signals import limitlearn as LL
days, sigma, cache_of, sectors = L.load()
fz = L.picks_frozen(days, sorted(days))
fro = {d: [{"c": c, "g": LL.GRID[0], "p0": 0} for c in fz[d]] for d in fz if d[:7] >= R.FIRST}
lo = R.replay(days, sectors)
import statistics as S
for lev, cap in ((1.0, None), (2.0, 0.06), (3.0, 0.06)):
    a = R.simulate(fro, days, sigma, cache_of, lev, "equal", cap)["_months"]
    b = R.simulate(lo, days, sigma, cache_of, lev, "equal", cap)["_months"]
    ea = eb = 7500.0; peak = 15000; dd = 0; ms = []
    corr_a, corr_b = [], []
    for m in sorted(a):
        s = ea + eb
        ea *= 1 + a[m] / 100; eb *= 1 + b.get(m, 0) / 100
        ms.append((ea + eb) / s - 1); corr_a.append(a[m]); corr_b.append(b.get(m, 0))
        peak = max(peak, ea + eb); dd = max(dd, 1 - (ea + eb) / peak)
    print(f"50/50 lev{lev} cap{cap}: end {ea+eb:.0f} monthDD {dd*100:.1f}% up {sum(x>0 for x in ms)/len(ms):.2f} worst {min(ms)*100:.1f}% corr {S.correlation(corr_a, corr_b):.2f}")
