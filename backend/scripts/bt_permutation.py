"""Permutation tests: could FIOS's walk-forward record be luck?

The WHOLE process is re-run on each shuffled world: the monthly re-pick over the full rule grid
(432 rules), then trading the next month. So the "best of many rules" search is paid for in every
shuffle, not only in the real run (a plain shuffle test of one fixed rule would miss that).

Statistic: average return per calendar day of the walk-forward process, Mar-Dec 2026, after costs.

Null worlds (each keeps every real statistic except the link being tested):
  stocks  The news picked random stocks: every candidate's return is replaced by the open->close
          return of a random tradable stock ON THE SAME DAY. Market moves, regime filters and the number
          of calls stay real; only "which stock the news pointed at" is destroyed.
  regime  The calm-market filter is luck: the day-level filter inputs (VIX percentile, Nifty gap,
          Nifty trend) are shuffled across days; the stock calls and their returns stay real.
  both    Both at once.
Price-history shuffles (the classic test for chart indicators) do not apply: FIOS's input is news,
not past prices, so the link to break is news -> stock and regime -> day.

Usage: python scripts/bt_permutation.py [n_perm=200]
Writes reports/bt_permutation.json.
"""
from __future__ import annotations

import itertools
import json
import multiprocessing as mp
import random
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bt_walkforward import COST, GRID, START, prepare  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CANDS = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
_BY = _DAYS = _UNI = None


def universe(days):
    from app.signals.universe import MIN_PRICE, NOT_INTRADAY, STOCKS
    out = {d: [] for d in days}
    for s in STOCKS:
        if s.ticker in NOT_INTRADAY:
            continue
        f = ROOT / "cache/prices" / f"{s.yahoo}.json"
        if not f.exists():
            continue
        px = json.loads(f.read_text())
        for d in days:
            b = px.get(d)
            if b and b[0] >= MIN_PRICE and b[0] > 0:
                out[d].append(b[3] / b[0] - 1)
    return out


def compile_world(by, days):
    """Per variant and day: arrays (net, velocity, ret) sorted by velocity, plus day features."""
    w = {}
    for v, per in by.items():
        w[v] = {}
        for d in days:
            lst = per.get(d, [])
            if not lst:
                continue
            lst = sorted(lst, key=lambda r: -(r["velocity"] or 0))
            w[v][d] = (np.array([abs(r["net"]) for r in lst]), np.array([-r["r_oc"] - COST for r in lst]))
    feats = {}
    for d in days:
        r0 = next((per[d][0] for per in by.values() if per.get(d)), None)
        feats[d] = (r0["vix_pct"], r0["ngap"], r0["nifty_tr5"]) if r0 else (None, None, None)
    return w, feats


def day_ret(w, feats, d, p):
    x = w[p["variant"]].get(d)
    if x is None:
        return 0.0
    vix, ngap, tr = feats[d]
    if p["vix"] is not None and vix is not None and vix > p["vix"]:
        return 0.0
    if p["ngap"] is not None and ngap is not None and ngap > p["ngap"]:
        return 0.0
    if p["trend"] is not None and tr is not None and tr > p["trend"]:
        return 0.0
    net, ret = x
    sel = ret[net >= p["min_net"]][:p["k"]]
    return float(sel.mean()) if len(sel) else 0.0


def tstat(x):
    x = np.asarray(x)
    s = x.std(ddof=1)
    return float(x.mean() / (s / np.sqrt(len(x)))) if len(x) > 2 and s > 0 else 0.0


def process(w, feats, days):
    ser = np.array([[day_ret(w, feats, d, p) for d in days] for p in CANDS])  # rules x days
    months = sorted({d[:7] for d in days if d[:7] >= START})
    dm = np.array([d[:7] for d in days])
    oos = []
    for m in months:
        past = dm < m
        ts = [tstat(ser[i, past]) for i in range(len(CANDS))]
        best = max(range(len(CANDS)), key=lambda i: (ts[i], -CANDS[i]["k"]))
        oos += list(ser[best, dm == m])
    return float(np.mean(oos)), tstat(oos)


def shuffled(kind, seed):
    rng = random.Random(seed)
    w = {v: dict(per) for v, per in _W.items()}
    feats = dict(_F)
    if kind in ("stocks", "both"):
        for v in w:
            for d, (net, ret) in w[v].items():
                uni = _UNI.get(d) or []
                if uni:
                    w[v][d] = (net, np.array([-rng.choice(uni) - COST for _ in ret]))
    if kind in ("regime", "both"):
        vals = [feats[d] for d in _DAYS]
        rng.shuffle(vals)
        feats = dict(zip(_DAYS, vals))
    return w, feats


def one(args):
    kind, seed = args
    w, f = shuffled(kind, seed)
    return kind, process(w, f, _DAYS)[0]


def init():
    global _W, _F, _DAYS, _UNI
    by, days = prepare()
    _DAYS = days
    _W, _F = compile_world(by, days)
    _UNI = universe(days)


def main(n: int = 200) -> None:
    init()
    real_mean, real_t = process(_W, _F, _DAYS)
    print(f"real process: {real_mean * 100:+.4f}%/day (t {real_t:.2f})", flush=True)
    jobs = [(k, s) for k in ("stocks", "regime", "both") for s in range(n)]
    with mp.Pool(4, initializer=init) as pool:
        res = pool.map(one, jobs, chunksize=4)
    out = {"real": {"avg_day_pct": round(real_mean * 100, 4), "t": round(real_t, 2)}, "n_perm": n, "nulls": {}}
    for k in ("stocks", "regime", "both"):
        xs = np.array([v for kk, v in res if kk == k])
        p = (1 + int((xs >= real_mean).sum())) / (1 + len(xs))
        out["nulls"][k] = {"p_value": round(p, 4), "null_mean_pct": round(float(xs.mean()) * 100, 4),
                           "null_p95_pct": round(float(np.percentile(xs, 95)) * 100, 4),
                           "null_max_pct": round(float(xs.max()) * 100, 4)}
        print(k, out["nulls"][k], flush=True)
    (ROOT / "reports/bt_permutation.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 200)
