"""
Learned trade selector: can a model that combines all of FIOS's indicators pick better trades
than the hand-made rules?

Target: the return of following the news direction (signal-aligned, vs Nifty, from the open).
Features (all known at the open):
  signal   |net|, side, confidence, conflicted, #events, direct vs second-order, lead event
           intensity / confidence / publishers (convergence) / velocity (share of its stories in
           the last 3h), age, stale share, Jev materiality of its headlines
  price    daily vol, move since the news (pre_sig), opening gap (gap_sig)
  regime   India VIX percentile, Nifty 5/20-day trend
  memory   how this stock (and its sector) reacted to the same driver+direction on earlier days
           (expanding means, previous days only)
Trained on the first 2/3 of the year, graded on the last 1/3. The trades taken are the top
predictions per day, in the direction the model expects (with or against the news).

Usage: python scripts/bt_model.py [variant=jevsoft]
"""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from bt_analyze import COST, load, score  # noqa: E402

NUM = ["absnet", "side", "conf", "conflicted", "n_events", "direct", "sigma_d", "pre_sig", "gap_sig", "lead_age_h",
       "stale", "vix_pct", "nifty_tr5", "nifty_tr20", "velocity", "publishers", "n_items", "lead_conf", "lead_int",
       "jev_moves", "mem_t", "mem_t_n", "mem_s", "mem_s_n", "mem_d", "mem_d_n", "side_x_tr5"]


def build(rows: list[dict], h: int):
    key = {1: "x_oc", 5: "x_5d"}[h]
    rows = [r for r in rows if r[key] is not None and abs(r["net"]) >= 0.15]
    rows.sort(key=lambda r: r["day"])
    # expanding "memory" of aligned 1-day returns by (driver,dir,ticker), (driver,dir,sector), (driver,dir)
    sums = defaultdict(lambda: [0.0, 0])
    pending: list[tuple[tuple, float]] = []
    cur = None
    for r in rows:
        if r["day"] != cur:
            for k, v in pending:
                sums[k][0] += v
                sums[k][1] += 1
            pending, cur = [], r["day"]
        s = 1 if r["net"] > 0 else -1
        drv = r.get("lead_driver") or r["driver"]
        kt, ks, kd = ("t", drv, s, r["ticker"]), ("s", drv, s, r["sector"]), ("d", drv, s)
        for name, k in (("mem_t", kt), ("mem_s", ks), ("mem_d", kd)):
            tot, n = sums[k]
            r[name] = tot / n if n >= 3 else 0.0  # shrunk to 0 until we have a few observations
            r[name + "_n"] = math.log1p(n)
        aligned = r["x_oc"] * s if r["x_oc"] is not None else None
        if aligned is not None:
            for k in (kt, ks, kd):
                pending.append((k, aligned))
    X, y, meta = [], [], []
    for r in rows:
        s = 1 if r["net"] > 0 else -1
        f = {"absnet": abs(r["net"]), "side": s, "direct": 1.0 if r["kind"] == "direct" else 0.0,
             "side_x_tr5": s * (r["nifty_tr5"] or 0)}
        vec = []
        for k in NUM:
            v = f[k] if k in f else r.get(k)
            vec.append(float(v) if v not in (None, "") else np.nan)
        X.append(vec)
        y.append(r[key] * s)
        meta.append((r["day"], r["ticker"], s, r.get(f"call_h{h}")))
    return np.array(X, dtype=float), np.array(y), meta


def trades_from(pred, y, meta, top_k: int, min_pred: float, allow_fade: bool):
    by_day = defaultdict(list)
    for p, yy, m in zip(pred, y, meta):
        by_day[m[0]].append((p, yy, m))
    out = []
    for d, lst in by_day.items():
        cand = [(abs(p) if allow_fade else p, (1 if p > 0 else -1) if allow_fade else 1, yy, m) for p, yy, m in lst]
        cand = [c for c in cand if c[0] >= min_pred]
        cand.sort(key=lambda c: -c[0])
        for score_, sgn, yy, m in cand[:top_k]:
            out.append((d, yy * sgn, m, sgn))
    return out


def main(variant: str) -> None:
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.linear_model import Ridge

    rows = [r for r in load(ROOT / "reports" / "bt_rows.csv") if r["variant"] == variant]
    for r in rows:
        for k in ("velocity", "publishers", "n_items", "lead_conf", "lead_int", "jev_moves", "nifty_tr20", "n_events"):
            v = r.get(k)
            r[k] = float(v) if v not in (None, "") else None
    days = sorted({r["day"] for r in rows})
    cut = days[int(len(days) * 2 / 3)]
    report = {"variant": variant, "train": [days[0], cut], "test": [cut, days[-1]], "results": {}}
    for h in (1, 5):
        X, y, meta = build(rows, h)
        tr = np.array([m[0] < cut for m in meta])
        te = ~tr
        # validation = last 20% of train days, for early stopping / choosing the model
        tdays = sorted({m[0] for m, t in zip(meta, tr) if t})
        vcut = tdays[int(len(tdays) * 0.8)]
        fit = np.array([m[0] < vcut for m in meta]) & tr
        val = tr & ~fit
        yc = np.clip(y, -0.08, 0.08)  # tame outliers
        models = {
            "gbm": HistGradientBoostingRegressor(max_depth=3, learning_rate=0.04, max_iter=300, min_samples_leaf=200,
                                                 l2_regularization=1.0, early_stopping=True, validation_fraction=0.15,
                                                 random_state=0),
            "ridge": None,
        }
        res = {}
        for name, mdl in models.items():
            if name == "ridge":
                Xf = np.nan_to_num(X)
                mu, sd = Xf[fit].mean(0), Xf[fit].std(0) + 1e-9
                mdl = Ridge(alpha=50.0).fit((Xf[fit] - mu) / sd, yc[fit])
                pv = mdl.predict((Xf[val] - mu) / sd)
                mdl2 = Ridge(alpha=50.0).fit((Xf[tr] - mu) / sd, yc[tr])
                pt = mdl2.predict((Xf[te] - mu) / sd)
                coefs = dict(zip(NUM, np.round(mdl2.coef_, 5).tolist()))
            else:
                mdl.fit(X[fit], yc[fit])
                pv = mdl.predict(X[val])
                mdl.fit(X[tr], yc[tr])
                pt = mdl.predict(X[te])
                coefs = None
            ic_val = float(np.corrcoef(pv, y[val])[0, 1])
            ic_te = float(np.corrcoef(pt, y[te])[0, 1])
            vm = [m for m, v in zip(meta, val) if v]
            tm = [m for m, t in zip(meta, te) if t]
            grid = {}
            for k in (3, 5, 10):
                for fade in (False, True):
                    tv = trades_from(pv, y[val], vm, k, 0.0, fade)
                    tt = trades_from(pt, y[te], tm, k, 0.0, fade)
                    grid[f"top{k}{'_fade' if fade else ''}"] = {
                        "val": score([(d, x) for d, x, _, _ in tv], COST[h]),
                        "test": score([(d, x) for d, x, _, _ in tt], COST[h])}
            res[name] = {"ic_val": round(ic_val, 4), "ic_test": round(ic_te, 4), "trades": grid, "coefs": coefs}
        # baseline: all signals in the news direction, and current SELL-only MC rule
        base_all = score([(m[0], yy) for yy, m, t in zip(y, meta, te) if t and abs(X[0][0]) >= 0], COST[h])
        sell = [(m[0], yy) for yy, m, t, x in zip(y, meta, te, X) if t and m[2] < 0 and x[0] >= 0.3
                and m[3] in ("SELL", "STRONG SELL")]
        res["baseline_all_news_direction"] = base_all
        res["baseline_sell_rule"] = score(sell, COST[h])
        report["results"][f"{h}D"] = res
        print(f"\n== {h}D  baseline SELL rule test {res['baseline_sell_rule']}")
        for name in ("gbm", "ridge"):
            r = res[name]
            print(f"  {name}: IC val {r['ic_val']:+.3f} test {r['ic_test']:+.3f}")
            for g, v in r["trades"].items():
                print(f"     {g:10} val {v['val']}\n                test {v['test']}")
    (ROOT / "reports" / "bt_model.json").write_text(json.dumps(report, indent=1, default=str))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "jevsoft")
