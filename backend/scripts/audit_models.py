"""Audit FIOS's forecasting numbers against what actually happened.

A. Monte Carlo risk engine (no signal): do the 5-95% / 25-75% ranges contain the real move as often as
   they claim (90% / 50%)? Checked close->close (what the model simulates) and open->close (the trade).
B. Stop probability: does p_stop match how often a 2.5-sigma stop was really touched intraday?
C. Signal probabilities: is p_up (with the news tilt) calibrated? (reports/bt_rows.csv, call days)
Writes reports/audit_models.json.
"""
from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.signals import montecarlo  # noqa: E402
from app.signals.universe import STOCKS  # noqa: E402


def sample(n=4000, seed=7):
    rng = random.Random(seed)
    data = {}
    for s in STOCKS:
        f = ROOT / "cache/prices" / f"{s.yahoo}.json"
        if f.exists():
            d = json.loads(f.read_text())
            days = sorted(d)
            if len(days) > 300:
                data[s.ticker] = (days, d)
    keys = list(data)
    out = []
    while len(out) < n:
        t = rng.choice(keys)
        days, d = data[t]
        i = rng.randrange(260, len(days) - 6)
        out.append((t, days, d, i))
    return out


def band(x, lo, hi):
    return float(np.mean([(a >= l) and (a <= h) for a, l, h in zip(x, lo, hi)]))


def audit_mc(params=None, n=4000):
    rows = []
    for t, days, d, i in sample(n):
        px = np.array([d[k][3] for k in days[:i]])
        o, hi, lo, c = d[days[i]]
        pc = px[-1]
        res = montecarlo.evaluate(px, None, 1, 2000, seed=i, spot=pc)
        trade = montecarlo.evaluate(px, None, 1, 2000, seed=i, spot=o)  # no signal -> HOLD -> long plan
        r5 = montecarlo.evaluate(px, None, 5, 2000, seed=i + 1, spot=pc)
        q = res["range_pct"]
        sd = res["daily_vol_pct"] / 100
        stp = max(2.5 * sd, 0.01)
        rows.append({"cc": (c / pc - 1) * 100, "oc": (c / o - 1) * 100, "q": q, "q5": r5["range_pct"],
                     "c5": (d[days[i + 4]][3] / pc - 1) * 100, "sd": sd,
                     "stop_up": hi / o - 1 >= stp, "stop_dn": 1 - lo / o >= stp,
                     "p_stop_model": trade["plan"]["p_stop"],
                     "long_stop_hit": 1 - lo / o >= trade["plan"]["stop_pct"] / 100, "abs_oc_sd": abs(c / o - 1) / sd,
                     "abs_cc_sd": abs(c / pc - 1) / sd})
    q = lambda k: [r["q"][k] for r in rows]  # noqa: E731
    out = {
        "n": len(rows),
        "close_to_close_1d": {"in_5_95": band([r["cc"] for r in rows], q("p5"), q("p95")),
                              "in_25_75": band([r["cc"] for r in rows], q("p25"), q("p75")),
                              "below_p5": float(np.mean([r["cc"] < r["q"]["p5"] for r in rows]))},
        "open_to_close": {"in_5_95": band([r["oc"] for r in rows], q("p5"), q("p95")),
                          "in_25_75": band([r["oc"] for r in rows], q("p25"), q("p75"))},
        "close_to_close_5d": {"in_5_95": band([r["c5"] for r in rows], [r["q5"]["p5"] for r in rows], [r["q5"]["p95"] for r in rows]),
                              "in_25_75": band([r["c5"] for r in rows], [r["q5"]["p25"] for r in rows], [r["q5"]["p75"] for r in rows])},
        "plan_p_stop_model": float(np.mean([r["p_stop_model"] for r in rows])),
        "plan_p_stop_actual": float(np.mean([r["long_stop_hit"] for r in rows])),
        "stop_2p5sigma_touched_per_side": float(np.mean([r["stop_up"] for r in rows] + [r["stop_dn"] for r in rows])),
        "oc_move_vs_cc_move": float(np.median([r["abs_oc_sd"] for r in rows]) / np.median([r["abs_cc_sd"] for r in rows])),
    }
    return out, rows


def audit_signal():
    rows = list(csv.DictReader(open(ROOT / "reports/bt_rows.csv")))
    rows = [r for r in rows if r["variant"] == "jevsoft" and r.get("pup_h1") not in (None, "") and r["r_oc"] not in (None, "")]
    p = np.array([float(r["pup_h1"]) for r in rows])
    p_cal = np.array([montecarlo.calibrated_p_up(x, 1) for x in p])
    y = np.array([float(r["r_oc"]) > 0 for r in rows])
    bins = [(0, .4), (.4, .46), (.46, .5), (.5, .54), (.54, .6), (.6, 1)]
    cal = []
    for lo, hi in bins:
        m = (p >= lo) & (p < hi)
        if m.sum():
            cal.append({"model_p_up": f"{lo:.2f}-{hi:.2f}", "n": int(m.sum()), "mean_model": round(float(p[m].mean()), 3),
                        "actual_up": round(float(y[m].mean()), 3)})
    brier = float(np.mean((p - y) ** 2))
    brier_cal = float(np.mean((p_cal - y) ** 2))
    base = float(np.mean((y.mean() - y) ** 2))
    sells = [r for r in rows if r["call_h1"] in ("SELL", "STRONG SELL")]
    return {"n": len(rows), "calibration": cal, "brier": round(brier, 4), "brier_calibrated": round(brier_cal, 4), "brier_climatology": round(base, 4),
            "sell_calls": {"n": len(sells), "model_p_down": round(float(np.mean([1 - float(r["pup_h1"]) for r in sells])), 3),
                           "actual_down": round(float(np.mean([float(r["r_oc"]) < 0 for r in sells])), 3)}}


if __name__ == "__main__":
    mc, _ = audit_mc()
    sig = audit_signal()
    res = {"monte_carlo": mc, "signal_probabilities": sig}
    (ROOT / "reports/audit_models.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))
