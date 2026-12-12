"""Robustness checks of the walk-forward ridge learner (bt_learn.py): cost margins, one compounding account
Jan 2023 -> Dec 2026, worse fills, 2x leverage, 15% of days missed. FIOS_LEARN_STRICT=1: pre-open inputs only.
Output: reports/bt_learn_checks.txt and reports/bt_learn_checks_strict.txt"""
import sys, json, random, statistics as st
sys.path.insert(0,'/home/user/FIOS1/backend/scripts'); sys.path.insert(0,'/home/user/FIOS1/backend')
import bt_learn as L
from bt_learn import S, pool, ROOT
days, sigma, cache_of, sectors = L.load()
pred = L.walk_forward(days, sectors, "R")
def picks_m(margin, rails=False):
    return {d:[c for p,c in lst if p>margin and (not rails or L.rails_ok(days[d],c))][:pool.K_CAP] for d,lst in pred.items()}
nx = {}
for c in ("cache/bt2022","cache"):
    nx.update(json.loads((ROOT/c/"prices"/"_NSEI.json").read_text()))
def chain(picks, lev=3.0, miss=0.0, seed=0, worse=False):
    rng=random.Random(seed); eq=15000.0; out={}
    S.LEV=lev
    e0,s0=S.EXIT_1515,S.STOP_SLIP
    if worse: S.EXIT_1515,S.STOP_SLIP=e0+0.001,0.003
    for lab,(a,b),cache in (("2023-25",("2023-01-01","2025-11-30"),"cache/bt2022"),("2026",("2025-12-01","2026-12-31"),"cache")):
        din=[d for d in sorted(days) if a<=d<=b]
        S.PRICES=ROOT/cache/"prices"; S.START_CAPITAL=eq
        p={d:(picks.get(d,[]) if rng.random()>=miss else []) for d in din}
        r=S.run(p,sigma,True,False); eq=r["end_rs"]; out[lab]=(r["end_rs"],r["max_drawdown_pct"])
    S.EXIT_1515,S.STOP_SLIP=e0,s0; S.LEV=3.0; S.START_CAPITAL=15000.0
    return out
for m in (0.0, 0.001, 0.002):
    p=picks_m(m)
    v=[L.day_ret(p.get(d,[])) for d in sorted(pred)]
    by={}
    for per,(a,b) in L.PERIODS.items():
        x=[L.day_ret(p.get(d,[])) for d in sorted(pred) if a<=d<=b]; by[per]=(round(100*st.mean(x),3),L.tstat(x),sum(1 for y in x if y))
    mk=[(-c["r_oc"]-pool.COST, nx[d][3]/nx[d][0]-1) for d in p for c in p[d] if d in nx]
    print("margin",m,"all avg",round(100*st.mean(v),3),"t",L.tstat(v),by,
          "vs_nifty_pct",round(100*st.mean(a+b for a,b in mk),3))
    print("   rupees 3x",chain(p),"| worse fills",chain(p,worse=True),"| 2x",chain(p,lev=2.0))
    ends=sorted(chain(p,miss=0.15,seed=s)["2026"][0] for s in range(40)); print("   15% days missed end Dec26 median",ends[20],"p10",ends[4])
fz=L.picks_frozen(days,[d for d in sorted(pred)])
print("frozen rupees 3x",chain(fz),"worse",chain(fz,worse=True))
