"""
Does Microsoft qlib's standard recipe help FIOS? qlib's Alpha158 factors (157 of its 158; VWAP0 needs a VWAP
series Yahoo doesn't give) + its LightGBM benchmark model (the hyper-parameters of
examples/benchmarks/LightGBM/workflow_config_lightgbm_Alpha158.yaml), rebuilt on FIOS's 166 stocks (qlib has no
Python 3.13 wheel; the formulas are re-implemented here from qlib/contrib/data/loader.py).

Target: the stock's open->close return on the trading day (what FIOS trades, MIS intraday), from factors at the
previous close; cross-sectionally z-scored per day for training, as qlib does (CSZScoreNorm).

Uses tested against today's live strategy (live split + half size on downtrend shorts):
  U1 qlib alone: each day long the 5 highest and short the 5 lowest scores (market at the open)
  U2 qlib alone, shorts only: short the 5 lowest scores
  U3 live + qlib as a check: half size on live shorts whose qlib score is in the day's top 30% (predicted to rise)
  U4 live + qlib as a check: no trade on those shorts (their slice stays unused)
  U5 live split + qlib shorts as a third book (thirds)

  --stage 1  train Apr 2020 - Dec 2022, early stopping on 2023; report 2023 and 2024 (2024 = unseen).
             A use passes if in 2024 it ends higher, worst fall not higher (+1 point), still higher with fills 0.1%
             worse, and it also ends higher in 2023.
  --stage 2  refit: train Apr 2020 - Dec 2023, early stopping on 2024; run the passers ONCE on Jan 2025 - today.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view as swv

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_fullfeed as FF  # noqa: E402
import bt_learn as L  # noqa: E402
import bt_meta as M  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER, intraday_block  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OHLCV = ROOT / "cache" / "qlib" / "ohlcv"
W = (5, 10, 20, 30, 60)
EPS = 1e-12
PARAMS = {"objective": "regression", "colsample_bytree": 0.8879, "learning_rate": 0.2, "subsample": 0.8789,
          "lambda_l1": 205.6999, "lambda_l2": 580.9768, "max_depth": 8, "num_leaves": 210, "num_threads": 8,
          "verbosity": -1, "seed": 7}
K = 5


def roll(x: np.ndarray, d: int, fn) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= d:
        out[d - 1:] = fn(swv(x, d))
    return out


def regress(y: np.ndarray, d: int):
    """Rolling OLS of y on 0..d-1: slope, R^2, residual of the last point."""
    s = np.full(len(y), np.nan); r2 = s.copy(); res = s.copy()
    if len(y) < d:
        return s, r2, res
    Y = swv(y, d)
    x = np.arange(d) - (d - 1) / 2
    sl = Y @ x / (x @ x)
    ym = Y.mean(1)
    fit_last = ym + sl * x[-1]
    sst = ((Y - ym[:, None]) ** 2).sum(1)
    s[d - 1:] = sl; r2[d - 1:] = sl ** 2 * (x @ x) / (sst + EPS); res[d - 1:] = Y[:, -1] - fit_last
    return s, r2, res


def alpha158(o, h, lo, c, v) -> dict[str, np.ndarray]:
    f = {}
    f["KMID"] = (c - o) / o; f["KLEN"] = (h - lo) / o; f["KMID2"] = (c - o) / (h - lo + EPS)
    f["KUP"] = (h - np.maximum(o, c)) / o; f["KUP2"] = (h - np.maximum(o, c)) / (h - lo + EPS)
    f["KLOW"] = (np.minimum(o, c) - lo) / o; f["KLOW2"] = (np.minimum(o, c) - lo) / (h - lo + EPS)
    f["KSFT"] = (2 * c - h - lo) / o; f["KSFT2"] = (2 * c - h - lo) / (h - lo + EPS)
    f["OPEN0"] = o / c; f["HIGH0"] = h / c; f["LOW0"] = lo / c
    pc = np.r_[np.nan, c[:-1]]; pv = np.r_[np.nan, v[:-1]]
    up, dn, ad = np.maximum(c - pc, 0), np.maximum(pc - c, 0), np.abs(c - pc)
    vup, vdn, vad = np.maximum(v - pv, 0), np.maximum(pv - v, 0), np.abs(v - pv)
    lv = np.log(v + 1)
    r = c / pc; lvr = np.log(v / np.where(pv > 0, pv, np.nan) + 1)
    wv = np.abs(c / pc - 1) * v
    s_ = pd.Series
    for d in W:
        rc = s_(c).rolling(d)
        f[f"ROC{d}"] = s_(c).shift(d).to_numpy() / c
        f[f"MA{d}"] = rc.mean().to_numpy() / c
        f[f"STD{d}"] = rc.std().to_numpy() / c
        sl, r2, rs = regress(c, d)
        f[f"BETA{d}"] = sl / c; f[f"RSQR{d}"] = r2; f[f"RESI{d}"] = rs / c
        mx, mn = s_(h).rolling(d).max().to_numpy(), s_(lo).rolling(d).min().to_numpy()
        f[f"MAX{d}"] = mx / c; f[f"MIN{d}"] = mn / c
        f[f"QTLU{d}"] = rc.quantile(0.8).to_numpy() / c; f[f"QTLD{d}"] = rc.quantile(0.2).to_numpy() / c
        f[f"RANK{d}"] = roll(c, d, lambda X: (X <= X[:, -1:]).mean(1))
        f[f"RSV{d}"] = (c - mn) / (mx - mn + EPS)
        im = roll(h, d, lambda X: X.argmax(1) + 1.0); jm = roll(lo, d, lambda X: X.argmin(1) + 1.0)
        f[f"IMAX{d}"] = im / d; f[f"IMIN{d}"] = jm / d; f[f"IMXD{d}"] = (im - jm) / d
        f[f"CORR{d}"] = s_(c).rolling(d).corr(s_(lv)).to_numpy()
        f[f"CORD{d}"] = s_(r).rolling(d).corr(s_(lvr)).to_numpy()
        cp, cn = s_(c > pc).astype(float).rolling(d).mean().to_numpy(), s_(c < pc).astype(float).rolling(d).mean().to_numpy()
        f[f"CNTP{d}"] = cp; f[f"CNTN{d}"] = cn; f[f"CNTD{d}"] = cp - cn
        sa = s_(ad).rolling(d).sum().to_numpy() + EPS
        sp, sn = s_(up).rolling(d).sum().to_numpy() / sa, s_(dn).rolling(d).sum().to_numpy() / sa
        f[f"SUMP{d}"] = sp; f[f"SUMN{d}"] = sn; f[f"SUMD{d}"] = sp - sn
        f[f"VMA{d}"] = s_(v).rolling(d).mean().to_numpy() / (v + EPS)
        f[f"VSTD{d}"] = s_(v).rolling(d).std().to_numpy() / (v + EPS)
        f[f"WVMA{d}"] = s_(wv).rolling(d).std().to_numpy() / (s_(wv).rolling(d).mean().to_numpy() + EPS)
        va = s_(vad).rolling(d).sum().to_numpy() + EPS
        vp, vn = s_(vup).rolling(d).sum().to_numpy() / va, s_(vdn).rolling(d).sum().to_numpy() / va
        f[f"VSUMP{d}"] = vp; f[f"VSUMN{d}"] = vn; f[f"VSUMD{d}"] = vp - vn
    return f


def build():
    """DataFrame: one row per (trading day, stock): factors at the previous close, the day's bar, label."""
    frames = []
    for t, st in STOCK_BY_TICKER.items():
        p = OHLCV / f"{st.yahoo}.json"
        if not p.exists():
            continue
        raw = json.loads(p.read_text())
        ds = sorted(d for d in raw if raw[d][4] > 0)
        if len(ds) < 120:
            continue
        a = np.array([raw[d] for d in ds])
        o, h, lo, c, v = a.T
        f = alpha158(o, h, lo, c, v)
        df = pd.DataFrame(f)
        df = df.shift(1)                               # factors known at the previous close
        lr = np.log(c / np.r_[np.nan, c[:-1]])
        df["_sig"] = pd.Series(lr).rolling(20).std().shift(1).clip(lower=0.003).to_numpy()
        df["_pc"] = np.r_[np.nan, c[:-1]]
        df["_o"], df["_h"], df["_l"], df["_c"] = o, h, lo, c
        df["_y"] = c / o - 1
        df["_d"], df["_t"] = ds, t
        frames.append(df.iloc[61:])
    data = pd.concat(frames, ignore_index=True).replace([np.inf, -np.inf], np.nan)
    feats = [c for c in data.columns if not c.startswith("_")]
    return data, feats


def zlabel(df):
    g = df.groupby("_d")["_y"]
    return ((df["_y"] - g.transform("mean")) / (g.transform("std") + EPS)).clip(-3, 3)


def fit(data, feats, train, valid):
    tr = data[(data["_d"] >= train[0]) & (data["_d"] <= train[1])]
    va = data[(data["_d"] >= valid[0]) & (data["_d"] <= valid[1])]
    dt = lgb.Dataset(tr[feats], zlabel(tr)); dv = lgb.Dataset(va[feats], zlabel(va))
    m = lgb.train(PARAMS, dt, 1000, valid_sets=[dv], callbacks=[lgb.early_stopping(50, verbose=False)])
    return m


def ic(data, span):
    x = data[(data["_d"] >= span[0]) & (data["_d"] <= span[1])]
    ics, rics = [], []
    for _, g in x.groupby("_d"):
        if len(g) > 20:
            ics.append(np.corrcoef(g["_s"], g["_y"])[0, 1]); rics.append(g["_s"].rank().corr(g["_y"].rank()))
    return {"ic": round(float(np.nanmean(ics)), 4), "rank_ic": round(float(np.nanmean(rics)), 4),
            "icir": round(float(np.nanmean(ics) / (np.nanstd(ics) + EPS)), 3), "days": len(ics)}


def qlib_book(data, span, sides):
    out = {}
    x = data[(data["_d"] >= span[0] + "-01") & (data["_d"] <= span[1] + "-31")]
    for d, g in x.groupby("_d"):
        g = g[[intraday_block(t, pc) is None for t, pc in zip(g["_t"], g["_pc"])]].sort_values("_s")
        day = []
        rows = []
        if -1 in sides:
            rows += [(-1, r) for r in g.head(K).to_dict("records")]
        if 1 in sides:
            rows += [(1, r) for r in g.tail(K).to_dict("records")]
        for side, r in rows:
            day.append({"t": r["_t"], "side": side, "lim": 0.0,
                        "m": {"pc": r["_pc"], "sig": r["_sig"], "o": r["_o"], "h": r["_h"], "l": r["_l"], "c": r["_c"]}})
        out[d] = day
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", type=int, choices=(1, 2), required=True)
    ap.add_argument("--all", action="store_true", help="stage 2: run every use (to decide on a paper-only tracker)")
    a = ap.parse_args()
    data, feats = build()
    print(f"{len(data)} stock-days, {data['_t'].nunique()} stocks, {len(feats)} Alpha158 factors", flush=True)
    if a.stage == 1:
        train, valid, spans = ("2020-04-01", "2022-12-31"), ("2023-01-01", "2023-12-31"), {"2023": ("2023-01", "2023-12"), "2024": ("2024-01", "2024-12")}
    else:
        train, valid, spans = ("2020-04-01", "2023-12-31"), ("2024-01-01", "2024-12-31"), {"2025-26": ("2025-01", "2026-12")}
    m = fit(data, feats, train, valid)
    data["_s"] = m.predict(data[feats], num_iteration=m.best_iteration)
    print(f"LightGBM trained on {train}, early stop on {valid}: {m.best_iteration} trees", flush=True)
    score = {(d, t): s for d, t, s in zip(data["_d"], data["_t"], data["_s"])}
    pct = data.groupby("_d")["_s"].rank(pct=True)
    pctmap = {(d, t): p for d, t, p in zip(data["_d"], data["_t"], pct)}

    days, sigma, cache_of, sectors = L.load()
    M.SECT[:] = sectors
    FF.SIG.update(sigma)
    od = M.orders(days, cache_of, sigma, FF.Globals())
    dn = lambda o: 0.5 if o["f"]["trend_dn"] > 0 else 1.0  # noqa: E731  (live today)
    high = lambda o: pctmap.get((o_day(o), o["t"]), 0.0) >= 0.7  # noqa: E731
    for d, lst in od.items():
        for o in lst:
            o["_d"] = d

    def o_day(o):
        return o["_d"]

    rep = ROOT / "reports" / "bt_qlib.json"
    out = json.loads(rep.read_text()) if rep.exists() else {}
    res = {"ic": {k: ic(data, (v[0] + "-01", v[1] + "-31")) for k, v in spans.items()}, "runs": {}}
    print("signal quality (qlib's IC, open->close):", res["ic"], flush=True)

    def uses(span):
        live = M.weighted(od, span, dn)
        return {
            "LIVE (split + downtrend half)": live,
            "U1 qlib alone long 5 + short 5": {"q": qlib_book(data, span, (1, -1))},
            "U2 qlib alone short 5": {"q": qlib_book(data, span, (-1,))},
            "U3 live, half size if qlib top 30%": M.weighted(od, span, lambda o: dn(o) * (0.5 if high(o) else 1.0)),
            "U4 live, skip if qlib top 30%": M.weighted(od, span, lambda o: 0.0 if high(o) else dn(o)),
            "U5 live + qlib short 5 (thirds)": {**live, "q": qlib_book(data, span, (-1,))},
        }

    passed = out.get("stage1", {}).get("passed", [])
    for k, span in spans.items():
        bk = uses(span)
        for name, books in bk.items():
            if a.stage == 2 and not a.all and name not in passed and not name.startswith("LIVE"):
                continue
            for w in (0.0, 0.001):
                r = FF.sim(books, first=span[0], last=span[1], worse=w)
                res["runs"][f"{k} | {name} | worse {w}"] = r
                print(f"{k:7s} {name:36s} worse {w:<5} {FF.fmt(r)}", flush=True)
    if a.stage == 1:
        R_ = res["runs"]
        ok = []
        base = lambda y, w=0.0: R_[f"{y} | LIVE (split + downtrend half) | worse {w}"]  # noqa: E731
        for name in uses(spans["2024"]):
            if name.startswith("LIVE"):
                continue
            g = lambda y, w=0.0: R_[f"{y} | {name} | worse {w}"]  # noqa: E731
            if (g("2024")["end_rs"] > base("2024")["end_rs"] and g("2024")["max_dd_pct"] <= base("2024")["max_dd_pct"] + 1
                    and g("2024", 0.001)["end_rs"] > base("2024", 0.001)["end_rs"] and g("2023")["end_rs"] > base("2023")["end_rs"]):
                ok.append(name)
        print("PASSED:", ok or "none", flush=True)
        res["passed"] = ok
        res["top_factors"] = dict(sorted(zip(feats, m.feature_importance("gain").round(1).tolist()), key=lambda z: -z[1])[:15])
        out["stage1"] = res
    else:
        out["stage2"] = res
    rep.write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
