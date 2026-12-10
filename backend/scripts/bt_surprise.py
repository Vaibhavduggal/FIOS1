"""Is FIOS's SELL 1D edge news skill, or just persistent drift in a few stocks (SpiceJet fell 75%
in the test year and FIOS called SELL on it 232 of 250 days)? Compare, on plain open->close
returns after realistic cost:
  * current rule (top 3 by news velocity), with and without SpiceJet
  * a no-news baseline: short the 3 stocks with the worst trailing 20-day return
  * 'news surprise': today's signal vs the stock's own trailing 20-day average signal, so a stock
    that is always in the news only trades when the news is unusually strong
Parameters chosen on the two train halves (robust = min t); the unseen third is shown once.
"""
from __future__ import annotations

import itertools
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bt_analyze import load  # noqa: E402
from app.signals.universe import STOCKS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
COST = 0.00136


def tstat(x):
    x = np.array(x)
    if len(x) < 8 or x.std(ddof=1) == 0:
        return 0.0
    return float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x))))


def summary(ser: dict[str, float], f) -> dict:
    x = [v for d, v in ser.items() if f(d)]
    return {"days": len(x), "avg_day_pct": round(float(np.mean(x)) * 100, 3) if x else None, "t": round(tstat(x), 2),
            "hit_days": round(float(np.mean(np.array(x) > 0)), 3) if x else None}


def main() -> None:
    rows = [r for r in load(ROOT / "reports/bt_rows.csv") if r["variant"] == "jevsoft"]
    for r in rows:
        r["velocity"] = float(r["velocity"]) if r.get("velocity") not in (None, "") else None
    days = sorted({r["day"] for r in rows})
    cut, mid = days[int(len(days) * 2 / 3)], days[int(len(days) / 3)]
    parts = {"train1": lambda d: d < mid, "train2": lambda d: mid <= d < cut, "test": lambda d: d >= cut}

    # signed net per (ticker, day); missing = 0 (no signal that day)
    net = defaultdict(dict)
    for r in rows:
        net[r["ticker"]][r["day"]] = r["net"]
    didx = {d: i for i, d in enumerate(days)}

    def baseline_net(t, d, n=20):
        i = didx[d]
        prev = [net[t].get(days[j], 0.0) for j in range(max(0, i - n), i)]
        return float(np.mean(prev)) if prev else 0.0

    sells = [r for r in rows if r["call_h1"] in ("SELL", "STRONG SELL") and r["r_oc"] is not None]
    for r in sells:
        r["base"] = baseline_net(r["ticker"], r["day"])
        r["surprise"] = r["net"] - r["base"]  # negative = more bearish than usual

    def series(pool, key, k, min_net=0.3, max_surprise=None, excl=()):
        byd = defaultdict(list)
        for r in pool:
            if abs(r["net"]) < min_net or r["ticker"] in excl:
                continue
            if max_surprise is not None and r["surprise"] > -max_surprise:
                continue
            byd[r["day"]].append(r)
        return {d: float(np.mean([-r["r_oc"] - COST for r in sorted(v, key=key)[:k]])) for d, v in byd.items()}

    out = {}
    vel = lambda r: -(r["velocity"] or 0)  # noqa: E731
    out["current (top 3 by velocity)"] = series(sells, vel, 3)
    out["current without SpiceJet"] = series(sells, vel, 3, excl=("SPICEJET",))

    # no-news momentum baseline over the whole universe
    px = {}
    for s in STOCKS:
        p = ROOT / "cache/prices" / f"{s.yahoo}.json"
        if p.exists():
            px[s.ticker] = json.loads(p.read_text())
    mom = {}
    for d in days:
        cand = []
        for t, bars in px.items():
            ks = [k for k in bars if k < d][-21:]
            if len(ks) < 21 or d not in bars:
                continue
            r20 = bars[ks[-1]][3] / bars[ks[0]][3] - 1
            cand.append((r20, bars[d][3] / bars[d][0] - 1, t))
        if cand:
            cand.sort()
            mom[d] = float(np.mean([-oc - COST for _, oc, _ in cand[:3]]))
    out["no-news baseline: short 3 worst 20-day losers"] = mom

    # news surprise: choose (k, min surprise) on train
    best, res = None, []
    for k, ms in itertools.product([1, 2, 3, 5], [0.1, 0.2, 0.3, 0.5, 0.8]):
        ser = series(sells, lambda r: r["surprise"], k, max_surprise=ms)
        sp = {p: summary(ser, f) for p, f in parts.items()}
        rob = min(sp["train1"]["t"], sp["train2"]["t"])
        res.append(((k, ms), rob, sp))
        if best is None or rob > best[1]:
            best = ((k, ms), rob, sp, ser)
    (k, ms), rob, _, ser = best
    out[f"news surprise (top {k}, >= {ms} stronger than usual)"] = ser
    ser2 = series(sells, lambda r: r["surprise"], k, max_surprise=ms, excl=("SPICEJET",))
    out["news surprise without SpiceJet"] = ser2

    report = {}
    for name, ser in out.items():
        report[name] = {p: summary(ser, f) for p, f in parts.items()}
        print(f"{name:52} " + "  ".join(f"{p}: {v['avg_day_pct']}% t={v['t']} n={v['days']}" for p, v in report[name].items()))
    sj = [r for r in sells if r["ticker"] == "SPICEJET"]
    report["_spicejet_sell_days"] = len({r["day"] for r in sj})
    report["_surprise_grid"] = [{"k": a[0], "min_surprise": a[1], "robust_t": b, **c} for a, b, c in res]
    (ROOT / "reports/bt_surprise.json").write_text(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
