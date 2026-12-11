"""Can the calm-market filter be made stronger? Walk-forward + permutation, same discipline as the rule.

Extra day-level filters, all known before 09:15 IST:
  spx_r1   S&P 500's last session return (US closes ~02:30 IST)      skip shorts if above a level
  nifty_r1 Nifty's previous-day return                              skip shorts if above a level
  vix_chg  India VIX's last 1-day change                            skip if above / below a level
  breadth  share of FIOS's universe that rose yesterday             skip shorts if above a level
  rvol     Nifty 10-day realised vol / 250-day                      skip if above a level
The monthly re-pick chooses among the CURRENT grid plus all combinations of these, on earlier months only,
then trades the next month (Mar-Dec 2026). If the extended process does not beat the current one on
those unseen months, and its regime part does not pass the permutation test, the current filter stays.

Usage: python scripts/bt_regime.py [n_perm=1000]   ->  reports/bt_regime.json
"""
from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bt_permutation import compile_world  # noqa: E402
from bt_walkforward import START, prepare  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASE = list(itertools.product(["base", "jevsoft"], [0.3, 0.5], [3, 5, 99]))  # variant, min_net, k
REG_OLD = {"vix": [None, 0.5, 0.66, 0.8], "ngap": [None, 0.0, 0.003], "trend": [None, 0.0, 0.01]}
REG_NEW = {"spx_r1": [None, 0.0, 0.005], "nifty_r1": [None, 0.0, 0.005],
           "vix_chg": [None, ("max", 0.05), ("min", -0.05)], "breadth": [None, 0.6], "rvol": [None, 1.0]}


def day_features(days):
    load = lambda n: json.loads((ROOT / "cache/prices" / n).read_text())  # noqa: E731
    nx, vx, sp = load("_NSEI.json"), load("_INDIAVIX.json"), load("_GSPC.json")
    nd, vd, sd = sorted(nx), sorted(vx), sorted(sp)
    from app.signals.universe import STOCKS
    px = {}
    for s in STOCKS:
        f = ROOT / "cache/prices" / f"{s.yahoo}.json"
        if f.exists():
            px[s.ticker] = json.loads(f.read_text())
    out = {}
    for d in days:
        prev_n = [x for x in nd if x < d]
        prev_v = [x for x in vd if x < d]
        prev_s = [x for x in sd if x < d]
        f = {}
        if len(prev_n) >= 2:
            f["nifty_r1"] = nx[prev_n[-1]][3] / nx[prev_n[-2]][3] - 1
            ups = [p[prev_n[-1]][3] > p[prev_n[-2]][3] for p in px.values() if prev_n[-1] in p and prev_n[-2] in p]
            f["breadth"] = float(np.mean(ups)) if ups else None
        if len(prev_n) >= 251:
            r = np.diff(np.log([nx[x][3] for x in prev_n[-251:]]))
            f["rvol"] = float(r[-10:].std() / r.std())
        if len(prev_v) >= 2:
            f["vix_chg"] = vx[prev_v[-1]][3] / vx[prev_v[-2]][3] - 1
        if len(prev_s) >= 2:
            f["spx_r1"] = sp[prev_s[-1]][3] / sp[prev_s[-2]][3] - 1
        out[d] = f
    return out


def regimes(grid):
    keys = list(grid)
    return keys, [dict(zip(keys, v)) for v in itertools.product(*grid.values())]


def masks(feats_old, feats_new, days, grid):
    """bool array (n_regimes, n_days): True = trading allowed that day."""
    keys, regs = regimes(grid)
    m = np.ones((len(regs), len(days)), dtype=bool)
    for j, d in enumerate(days):
        vix, ngap, tr = feats_old[d]
        fn = feats_new.get(d, {})
        for i, g in enumerate(regs):
            ok = True
            if g.get("vix") is not None and vix is not None and vix > g["vix"]:
                ok = False
            elif g.get("ngap") is not None and ngap is not None and ngap > g["ngap"]:
                ok = False
            elif g.get("trend") is not None and tr is not None and tr > g["trend"]:
                ok = False
            else:
                for k in ("spx_r1", "nifty_r1", "breadth", "rvol"):
                    if g.get(k) is not None and fn.get(k) is not None and fn[k] > g[k]:
                        ok = False
                        break
                vc = g.get("vix_chg")
                if ok and vc is not None and fn.get("vix_chg") is not None:
                    ok = fn["vix_chg"] <= vc[1] if vc[0] == "max" else fn["vix_chg"] >= vc[1]
            m[i, j] = ok
    return regs, m


def base_series(w, days):
    s = np.zeros((len(BASE), len(days)))
    for b, (v, mn, k) in enumerate(BASE):
        for j, d in enumerate(days):
            x = w[v].get(d)
            if x is None:
                continue
            net, ret = x
            sel = ret[net >= mn][:k]
            s[b, j] = sel.mean() if len(sel) else 0.0
    return s


def process(bser, m, days, ks):
    """Monthly re-pick over (base x regime) rules by past t-stat; returns OOS daily series and picks."""
    ser = bser[:, None, :] * m[None, :, :]  # base x regime x days
    flat = ser.reshape(-1, len(days))
    months = sorted({d[:7] for d in days if d[:7] >= START})
    dm = np.array([d[:7] for d in days])
    oos, picks = [], []
    kk = np.repeat(ks, m.shape[0])
    for mo in months:
        past = flat[:, dm < mo]
        mu, sd = past.mean(1), past.std(1, ddof=1)
        t = np.where(sd > 0, mu / (sd / np.sqrt(past.shape[1])), 0)
        best = int(np.lexsort((kk, -t))[0])  # highest t, then fewest stocks
        picks.append((mo, best))
        oos += list(flat[best, dm == mo])
    return np.array(oos), picks


def tstat(x):
    s = x.std(ddof=1)
    return float(x.mean() / (s / np.sqrt(len(x)))) if s > 0 else 0.0


def main(n_perm=1000):
    by, days = prepare()
    w, fo = compile_world(by, days)
    fn = day_features(days)
    bser = base_series(w, days)
    ks = np.array([b[2] for b in BASE])
    out = {}
    worlds = {"current": REG_OLD, "extended": {**REG_OLD, **REG_NEW}}
    built = {}
    for name, grid in worlds.items():
        regs, m = masks(fo, fn, days, grid)
        built[name] = (regs, m)
        oos, picks = process(bser, m, days, ks)
        out[name] = {"rules": len(BASE) * len(regs), "avg_day_pct": round(oos.mean() * 100, 4), "t": round(tstat(oos), 2),
                     "traded_days": int((oos != 0).sum()), "days": len(oos),
                     "picks": [(mo, {**dict(zip(["variant", "min_net", "k"], BASE[b // len(regs)])), **regs[b % len(regs)]})
                               for mo, b in picks]}
        print(name, {k: v for k, v in out[name].items() if k != "picks"}, flush=True)
    # permutation: shuffle ALL day-level filter inputs across days, re-run the whole extended re-pick
    rng = np.random.default_rng(5)
    for name in worlds:
        regs, m = built[name]
        real = out[name]["avg_day_pct"] / 100
        null = []
        for _ in range(n_perm):
            perm = rng.permutation(len(days))
            oos, _ = process(bser, m[:, perm], days, ks)
            null.append(oos.mean())
        null = np.array(null)
        out[name]["regime_perm_p"] = round((1 + int((null >= real).sum())) / (1 + n_perm), 4)
        print(name, "regime permutation p", out[name]["regime_perm_p"], flush=True)
    (ROOT / "reports/bt_regime.json").write_text(json.dumps(out, indent=1, default=str))
    for mo, p in out["extended"]["picks"]:
        print(mo, p)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 1000)
