"""Is FIOS finding which stock the news hits? Direction hit-rate of signals (whole day, overnight gap, tradable
open->close, vs Nifty) by news kind, and coverage of big stock-specific moves. Output: reports/bt_news_diag.txt"""
import csv, json, math, statistics as st, sys
from collections import defaultdict
sys.path.insert(0,'/home/user/FIOS1/backend')
from app.signals.universe import STOCK_BY_TICKER
def t(v): return st.mean(v)/(st.pstdev(v)/math.sqrt(len(v))) if len(v)>2 and st.pstdev(v)>0 else 0
for rows_path, cache, lab in (("reports/bt_rows_2022.csv","cache/bt2022","2022-25"),("reports/bt_rows.csv","cache","2026")):
    nx=json.loads(open(f"{cache}/prices/_NSEI.json").read()); nd=sorted(nx)
    g=defaultdict(lambda: defaultdict(list)); board={}
    for r in csv.DictReader(open(rows_path)):
        if r['variant']!='jevsoft' or not r['net'] or r['r_cc'] in ('',None): continue
        net=float(r['net']); board[(r['day'],r['ticker'])]=net
        if abs(net)<0.3: continue
        s=1 if net>0 else -1
        cc,oc=float(r['x_cc']),float(r['x_oc']); gap=cc-oc  # excess vs Nifty, close->close = gap + open->close
        key='company' if r['lead_driver'].startswith('company:') else ('macro-'+r['kind'])
        for k in ('ALL',key):
            g[k]['cc'].append(s*cc); g[k]['gap'].append(s*gap); g[k]['oc'].append(s*oc)
    print(f"== {lab}: signals |net|>=0.3, direction right? (vs Nifty)")
    for k,v in sorted(g.items(), key=lambda kv:-len(kv[1]['cc'])):
        n=len(v['cc'])
        print(f"  {k:16s} n={n:6d}  whole day(prev close->close): hit {sum(x>0 for x in v['cc'])/n:.1%} avg {100*st.mean(v['cc']):+.3f}% t {t(v['cc']):+.1f} | "
              f"overnight gap: hit {sum(x>0 for x in v['gap'])/n:.1%} avg {100*st.mean(v['gap']):+.3f}% | tradable open->close: hit {sum(x>0 for x in v['oc'])/n:.1%} avg {100*st.mean(v['oc']):+.3f}% t {t(v['oc']):+.1f}")
    # coverage: big stock-specific moves (excess vs Nifty > 3 sigma), did FIOS flag that stock in that direction before the open?
    days=set(d for d,_ in board); big=cov=cov_any=0; bigoc=covoc=0
    for tk,stck in STOCK_BY_TICKER.items():
        try: px=json.loads(open(f"{cache}/prices/{stck.yahoo}.json").read())
        except Exception: continue
        ds=sorted(px)
        for i in range(21,len(ds)):
            d=ds[i]
            if d not in days or d not in nx or ds[i-1] not in nx: continue
            rets=[math.log(px[ds[j]][3]/px[ds[j-1]][3]) for j in range(i-20,i)]
            sig=st.pstdev(rets)
            ex=math.log(px[d][3]/px[ds[i-1]][3])-math.log(nx[d][3]/nx[ds[i-1]][3])
            if sig>0 and abs(ex)>3*sig:
                big+=1; n=board.get((d,tk))
                if n is not None and abs(n)>=0.15:
                    cov_any+=1; cov+= (n>0)==(ex>0)
    print(f"  big stock moves (>3 sigma vs Nifty, prev close->close): {big}; FIOS had the stock flagged before the open: {cov_any/big:.1%}, in the right direction: {cov/big:.1%}")
