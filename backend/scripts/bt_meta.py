"""
A trading strategy on top of the live split, built on 2022-2023, checked and improved on 2024, then tested ONCE on
Jan 2025 - today.

The idea ("meta-labelling"): FIOS's news decides WHAT to short (the live split's two books: the re-picked old rule
and the self-learning limit model). A second model decides HOW MUCH to trust each order, from everything known
before the 09:15 open:
  order   which book, picked by both books, orders that day, the model's expected profit, limit distance
  news    strength, velocity, Jev score, age, number of sources, intensity
  chart   the stock at yesterday's close: trend up / down, 1- and 5-day move, RSI14, distance from 20-day high / low,
          yesterday's intraday move, volatility
  market  VIX level, Nifty 5- and 20-day trend, Nifty pre-open gap
  global  overnight S&P 500, USD/INR, Brent, US VIX
It is a ridge regression of each filled order's net return (after the real fill, stop, 15:15 exit and costs).

Stages (each run prints only its own years):
  --stage 1  fit on Jul 2022 - Dec 2023; choose ridge strength and the way to use the score by leave-one-month-out
             on those months; report 2024 (first unseen year) against the live split.
  --stage 2  the improved, frozen strategy (refit on Jul 2022 - Dec 2024, changes decided from stage 1 written in
             IMPROVE below); run ONCE on Jan 2025 - today against the live split.
Account rules as live: Rs15,000 fresh at the start of the test, 2x, half per book, limit fills, SL-M stop, 15:15
exit, charges, per-book kill switch, -6% month stop.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_fullfeed as FF  # noqa: E402
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_live_split as SP  # noqa: E402
from app.signals import limitlearn as LL  # noqa: E402

BUILD = ("2022-07", "2023-12")
CHECK = ("2024-01", "2024-12")
TEST = ("2025-01", "2026-12")
COST = 0.00106
ALPHAS = (1.0, 10.0, 100.0, 1000.0, 10000.0)
GLOB = ("spx", "usdinr", "brent", "usvix")
FEATS = (["learner", "both", "n_day", "p0", "lim_g",
          "abs_net", "vel", "jev", "jev_missing", "age", "log_nev", "lint",
          "trend_up", "trend_dn", "ret1", "ret5", "rsi", "below_hh20", "above_ll20", "prev_oc", "sig",
          "vix_pct", "nifty_tr5", "nifty_tr20", "ngap"] + [f"g:{k}" for k in GLOB])
_px: dict = {}


def chart(cache, t, d):
    k = (cache, t)
    if k not in _px:
        _px[k] = FF.Px(cache, t)
    return _px[k].tech.get(d)


def orders(days, cache_of, sigma, glob):
    """All orders both books place each day, with features and (if filled) the net return."""
    raw = {"rule": SP.rule_book(days), "learner": R.replay(days, SECT)}
    out = defaultdict(list)          # day -> [order]
    for b, book in raw.items():
        for d, lst in book.items():
            for o in lst:
                c = o["c"]
                px = R.prices(cache_of[d], c["t"])
                ds = sorted(px)
                if d not in px or ds.index(d) == 0:
                    continue
                tc = chart(cache_of[d], c["t"], d)
                if not tc:
                    continue
                pc = px[ds[ds.index(d) - 1]][3]
                op, hi, lo, cl = px[d][:4]
                sg = sigma.get((d, c["t"]), 0.02)
                lim = 0.0 if o["g"] <= LL.GRID[0] + 1e-9 else LL.tick_up(pc * math.exp(o["g"]))
                x = days[d]
                jv = FF.f(c.get("jev"), None)
                feat = {"learner": float(b == "learner"), "n_day": len(lst), "p0": float(o.get("p0") or 0.0) if b == "learner" else 0.0,
                        "lim_g": 0.0 if not lim else float(o["g"]) / max(sg, 1e-3),
                        "abs_net": abs(FF.f(c.get("net"))), "vel": FF.f(c.get("vel")), "jev": jv if jv is not None else 0.0,
                        "jev_missing": float(jv is None), "age": FF.f(c.get("age")), "log_nev": math.log1p(FF.f(c.get("nev"))),
                        "lint": FF.f(c.get("lint")),
                        **{k: tc[k] for k in ("trend_up", "trend_dn", "ret1", "ret5", "rsi", "below_hh20", "above_ll20", "prev_oc")},
                        "sig": tc["sig"] * 100, "vix_pct": FF.f(x.get("vix_pct"), 0.5), "nifty_tr5": FF.f(x.get("nifty_tr5")),
                        "nifty_tr20": FF.f(x.get("nifty_tr20")), "ngap": FF.f(x.get("ngap")) * 100,
                        **{f"g:{k}": glob.ret(k, d) * 100 for k in GLOB}}
                filled = not (lim and op < lim - 1e-9)
                ret = None
                if filled:
                    sp = max(2.5 * sg, 0.01)
                    stop = op * (1 + sp)
                    ex = stop * (1 + R.STOP_SLIP) if hi >= stop else cl + R.EXIT_1515 * op
                    ret = (op - ex) / op - COST
                out[d].append({"book": b, "t": c["t"], "side": -1, "lim": lim, "f": feat, "ret": ret,
                               "m": {"pc": pc, "sig": sg, "o": op, "h": hi, "l": lo, "c": cl}})
    for d, lst in out.items():
        both = defaultdict(set)
        for o in lst:
            both[o["t"]].add(o["book"])
        for o in lst:
            o["f"]["both"] = float(len(both[o["t"]]) == 2)
    return out


SECT: list = []


def in_span(d, span):
    return span[0] <= d[:7] <= span[1]


def matrix(rows):
    return np.array([[o["f"][k] for k in FEATS] for o in rows], float)


class Ridge:
    def __init__(self, rows, alpha):
        X = matrix(rows)
        y = np.clip(np.array([o["ret"] for o in rows]), -0.05, 0.05)
        self.mu, self.sd = X.mean(0), X.std(0) + 1e-9
        Z = (X - self.mu) / self.sd
        self.b0 = y.mean()
        self.w = np.linalg.solve(Z.T @ Z + alpha * np.eye(Z.shape[1]), Z.T @ (y - self.b0))

    def predict(self, rows):
        if not rows:
            return np.zeros(0)
        return self.b0 + ((matrix(rows) - self.mu) / self.sd) @ self.w


def filled_rows(od, span):
    return [o for d, lst in od.items() if in_span(d, span) for o in lst if o["ret"] is not None]


def loo_month(od, span, alpha):
    """Leave-one-month-out predictions for every order (filled or not) in span."""
    months = sorted({d[:7] for d in od if in_span(d, span)})
    pred = {}
    for mo in months:
        train = [o for d, lst in od.items() if in_span(d, span) and d[:7] != mo for o in lst if o["ret"] is not None]
        m = Ridge(train, alpha)
        for d, lst in od.items():
            if d[:7] == mo:
                for o, p in zip(lst, m.predict(lst)):
                    pred[id(o)] = p
    return pred


def apply(od, pred, policy, span):
    """Books for FF.sim. policy: base | skip (drop pred<0, its money goes to the book's other orders) |
    idle (pred<0 -> no trade, its slice stays unused) | half (pred<0 -> half size)."""
    books = {"rule": {}, "learner": {}}
    for d, lst in od.items():
        if not in_span(d, span):
            continue
        for b in books:
            day = []
            for o in lst:
                if o["book"] != b:
                    continue
                p = pred.get(id(o), 0.0) if pred else 0.0
                w = 1.0
                if policy != "base" and p < 0:
                    w = {"skip": None, "idle": 0.0, "half": 0.5}[policy]
                if w is None:
                    continue
                day.append({"t": o["t"], "side": -1, "lim": o["lim"], "m": o["m"], "w": w})
            books[b][d] = day
    return books


def run(books, span, worse=0.0):
    return FF.sim(books, first=span[0], last=span[1], worse=worse)


def quality(rows, pred):
    p = np.array([pred[id(o)] for o in rows])
    y = np.array([o["ret"] for o in rows])
    lo, hi = y[p < 0], y[p >= 0]
    return {"orders": len(y), "corr": round(float(np.corrcoef(p, y)[0, 1]), 3),
            "pred_neg_n": int(len(lo)), "pred_neg_avg_pct": round(100 * float(lo.mean()), 3) if len(lo) else None,
            "pred_pos_n": int(len(hi)), "pred_pos_avg_pct": round(100 * float(hi.mean()), 3) if len(hi) else None}


def feature_buckets(rows):
    """Average net return of filled orders by simple feature buckets (diagnostics for the improve step)."""
    out = {}
    for k in FEATS:
        v = np.array([o["f"][k] for o in rows]); y = np.array([o["ret"] for o in rows])
        if len(set(v.tolist())) <= 2:
            cuts = [(f"{k}=0", v == 0), (f"{k}=1", v != 0)]
        else:
            q = np.quantile(v, [1 / 3, 2 / 3])
            cuts = [(f"{k} low", v <= q[0]), (f"{k} mid", (v > q[0]) & (v <= q[1])), (f"{k} high", v > q[1])]
        out[k] = {n: (int(m.sum()), round(100 * float(y[m].mean()), 3) if m.sum() else None) for n, m in cuts}
    return out


def choose(od, span):
    """Pick ridge strength and policy using only months in span (leave-one-month-out)."""
    base_r = run(apply(od, None, "base", span), span)
    best = None
    table = {}
    for a in ALPHAS:
        pred = loo_month(od, span, a)
        for pol in ("skip", "idle", "half"):
            r = run(apply(od, pred, pol, span), span)
            table[f"alpha {a:g} {pol}"] = r
            ok = r["max_dd_pct"] <= base_r["max_dd_pct"] + 1.0
            key = (ok, r["end_rs"])
            if best is None or key > best[0]:
                best = (key, a, pol)
            print(f"  [{span[0]}..{span[1]} leave-one-month-out] alpha {a:>7g} {pol:5s} {FF.fmt(r)}", flush=True)
    print(f"  [{span[0]}..{span[1]}] live split                {FF.fmt(base_r)}", flush=True)
    return best[1], best[2], base_r, table


def compare(od, model, pol, span, tag):
    pred = {id(o): p for d, lst in od.items() if in_span(d, span) for o, p in zip(lst, model.predict(lst))}
    res = {}
    for worse in (0.0, 0.001):
        for name, bk in (("live split", apply(od, None, "base", span)), ("new strategy", apply(od, pred, pol, span))):
            r = run(bk, span, worse)
            res[f"{name} | worse {worse}"] = r
            print(f"{tag} {name:13s} worse {worse:<5} {FF.fmt(r)}", flush=True)
    res["quality"] = quality(filled_rows(od, span), pred)
    print(f"{tag} score quality: {res['quality']}", flush=True)
    return res


# Stage 1 (2024) finding: the 29-input score is noise (corr 0.025 with the result on 2024; most inputs change sign
# between 2022-23 and 2024), so it is dropped. Effects with the same sign and a real size in BOTH 2022-23 and 2024:
#   shorting a stock that has already fallen loses (downtrend: -0.16% / -0.13% per trade; RSI in the bottom third:
#   -0.23% / -0.08%), while the rest earn (+0.03% / +0.18%); a stock picked by both books does better.
# Stage 2 candidates, each judged on Jul 2022 - Dec 2024 only (end higher, worst fall not higher (+1 point), still
# higher with fills 0.1% worse, higher in both 2022-23 and 2024); the passers are combined and frozen:
#   I1 half size when the stock has already fallen (downtrend or RSI in the bottom third), the slice stays unused
#   I2 half size on downtrend only
#   I3 stop at 2.0 sigma instead of 2.5
IMPROVE = {"drop": "29-input ridge score", "candidates": ["I1", "I2", "I3"]}


def weighted(od, span, fn):
    books = {"rule": {}, "learner": {}}
    for d, lst in od.items():
        if in_span(d, span):
            for b in books:
                books[b][d] = [{"t": o["t"], "side": -1, "lim": o["lim"], "m": o["m"], "w": fn(o)} for o in lst if o["book"] == b]
    return books


def stage2(od):
    fit = (BUILD[0], CHECK[1])
    rsi_cut = float(np.quantile([o["f"]["rsi"] for o in filled_rows(od, BUILD)], 1 / 3))
    fallen = lambda o: o["f"]["trend_dn"] > 0 or o["f"]["rsi"] <= rsi_cut  # noqa: E731
    cands = {"I1 half size if already fallen": (lambda o: 0.5 if fallen(o) else 1.0, 2.5),
             "I2 half size on downtrend": (lambda o: 0.5 if o["f"]["trend_dn"] > 0 else 1.0, 2.5),
             "I3 stop 2.0 sigma": (lambda o: 1.0, 2.0)}
    base_fn = (lambda o: 1.0, 2.5)

    def evaluate(fn, sk):
        r = lambda sp, w=0.0: FF.sim(weighted(od, sp, fn), first=sp[0], last=sp[1], worse=w, stop_k=sk)  # noqa: E731
        return {"fit": r(fit), "fit_worse": r(fit, 0.001), "h1": r(BUILD), "h2": r(CHECK)}

    def ok(e, b):
        return (e["fit"]["end_rs"] > b["fit"]["end_rs"] and e["fit"]["max_dd_pct"] <= b["fit"]["max_dd_pct"] + 1
                and e["fit_worse"]["end_rs"] > b["fit_worse"]["end_rs"] and e["h1"]["end_rs"] > b["h1"]["end_rs"]
                and e["h2"]["end_rs"] > b["h2"]["end_rs"])

    def line(n, e):
        return (f"{n:34s} 2022-24 end {e['fit']['end_rs']:>6} dd {e['fit']['max_dd_pct']:>5} | worse {e['fit_worse']['end_rs']:>6}"
                f" | 2022-23 {e['h1']['end_rs']:>6} | 2024 {e['h2']['end_rs']:>6}")

    base = evaluate(*base_fn)
    print(line("live split", base), flush=True)
    res, passed = {"rsi_cut": rsi_cut, "live": base}, []
    for n, (fn, sk) in cands.items():
        e = evaluate(fn, sk)
        res[n] = {**e, "passed": ok(e, base)}
        print(line(n, e) + ("   PASSED" if ok(e, base) else ""), flush=True)
        if ok(e, base):
            passed.append(n)
    sizing = [n for n in passed if n[:2] in ("I1", "I2")]
    if len(sizing) > 1:   # I1 and I2 overlap: keep the one that ends higher
        keep = max(sizing, key=lambda n: res[n]["fit"]["end_rs"])
        passed = [n for n in passed if n[:2] == "I3" or n == keep]
    fn = next((cands[n][0] for n in passed if n[:2] in ("I1", "I2")), base_fn[0])
    sk = 2.0 if any(n[:2] == "I3" for n in passed) else 2.5
    if len(passed) > 1:
        e = evaluate(fn, sk)
        print(line("COMBINED", e), flush=True)
        if not ok(e, base):
            best = max(passed, key=lambda n: res[n]["fit"]["end_rs"])
            passed = [best]
            fn, sk = cands[best]
    res["frozen"] = passed or ["nothing passed: the live split as it is"]
    print("FROZEN:", res["frozen"], flush=True)
    test = {}
    for name, (f_, k_) in (("live split", base_fn), ("new strategy", (fn, sk))):
        for w in (0.0, 0.001):
            r = FF.sim(weighted(od, TEST, f_), first=TEST[0], last=TEST[1], worse=w, stop_k=k_)
            test[f"{name} | worse {w}"] = r
            print(f"TEST 2025-26 {name:13s} worse {w:<5} {FF.fmt(r)}", flush=True)
    res["test_2025_26"] = test
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", type=int, choices=(1, 2), required=True)
    a = ap.parse_args()
    days, sigma, cache_of, sectors = L.load()
    SECT[:] = sectors
    FF.SIG.update(sigma)
    print("building orders and features ...", flush=True)
    od = orders(days, cache_of, sigma, FF.Globals())
    rep = FF.ROOT / "reports" / "bt_meta.json"
    out = json.loads(rep.read_text()) if rep.exists() else {}
    if a.stage == 1:
        alpha, pol, base_b, table = choose(od, BUILD)
        print(f"CHOSEN on {BUILD}: alpha {alpha:g}, policy {pol}", flush=True)
        model = Ridge(filled_rows(od, BUILD), alpha)
        coef = dict(sorted(zip(FEATS, (model.w * 1e4).round(2).tolist()), key=lambda z: -abs(z[1])))
        print("weights (bp per 1 sd):", coef, flush=True)
        check = compare(od, model, pol, CHECK, "2024")
        out["stage1"] = {"build": BUILD, "check": CHECK, "alpha": alpha, "policy": pol, "build_live": base_b,
                         "build_table": table, "weights_bp_per_sd": coef, "check_2024": check,
                         "buckets_build": feature_buckets(filled_rows(od, BUILD)),
                         "buckets_2024": feature_buckets(filled_rows(od, CHECK))}
    else:
        out["stage2"] = {"improve": IMPROVE, **stage2(od)}
    rep.write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
