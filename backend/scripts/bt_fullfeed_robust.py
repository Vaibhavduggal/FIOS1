"""Fairness check of scripts/bt_fullfeed.py: did the full feed lose because the model fitted noise? Re-run with
much stronger ridge shrinkage, and with trades limited to stocks that have news that day."""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_fullfeed as FF  # noqa: E402

data, _ = FF.build()
hn = FF.IDX["has_news"]
news_only = {}
for d, (X0, dX, meta) in data.items():
    m = X0[:, hn] > 0
    if m.any():
        news_only[d] = (X0[m], dX[m], [x for x, k in zip(meta, m) if k])
res = {}
for uni_name, uni in (("all stocks", data), ("news stocks only", news_only)):
    for gname, groups in (("news", ("N",)), ("news+tech", ("N", "T")), ("full feed", ("N", "M", "T", "F", "S"))):
        for alpha in (30.0, 300.0, 3000.0, 30000.0):
            book = FF.walk(uni, groups, alpha=alpha)
            for worse in (0.0, 0.001):
                r = FF.sim({"ff": book}, worse=worse)
                k = f"{uni_name} | {gname} | alpha {alpha:g} | worse {worse}"
                res[k] = r
                print(f"{k:56s} {FF.fmt(r)}", flush=True)
(FF.ROOT / "reports" / "bt_fullfeed_robust.json").write_text(json.dumps(res, indent=1))
