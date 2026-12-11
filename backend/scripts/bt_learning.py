"""Would background learning have made FIOS better over the past year?

Replays Dec 2025 - Dec 2026 day by day. Every learner only sees results of days before the day it trades
(a candidate's open->close result is known after that day's close and used from the next day). Trading is
evaluated Mar-Dec 2026 (190 days), the same window as scripts/bt_walkforward.py, so every number is
comparable with the current FIOS (+0.076%/day, t 2.01; capped at 5 stocks +0.088%, t 2.27).

    python scripts/bt_learning.py   -> reports/bt_learning.json (and a printed summary)

Nothing here changes FIOS. Variants:
  current   monthly re-pick of the filter grid, top 5 by news velocity (what FIOS runs)
  daily     the same grid re-picked every day
  story_*   current rule + a per-story-type scorecard (mute or tilt by its past results)
  sector_*  / stock_*: the same scorecard by sector / by stock
  ml_*      a model retrained every day on every past candidate (ridge / gradient boosting)
  guard     each month, run whichever of current / best learner did better over the past 60 days
"""
from __future__ import annotations

import csv
import json
import math
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.signals import pool  # noqa: E402
from app.signals.universe import NOT_INTRADAY  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
COST = pool.COST
START = "2026-03"
STOP_SIGMA = 2.5


def fnum(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def load(side: str = "SELL") -> dict[str, dict]:
    calls = ("SELL", "STRONG SELL") if side == "SELL" else ("BUY", "STRONG BUY")
    nx = json.loads((ROOT / "cache/prices/_NSEI.json").read_text())
    nd = sorted(nx)
    ngap = {nd[i]: nx[nd[i]][0] / nx[nd[i - 1]][3] - 1 for i in range(1, len(nd))}
    days: dict[str, dict] = {}
    for r in csv.DictReader(open(ROOT / "reports/bt_rows.csv")):
        if r["variant"] != "jevsoft":
            continue
        d = days.setdefault(r["day"], {"cands": [], "vix_pct": None, "nifty_tr5": None, "ngap": ngap.get(r["day"])})
        for f in ("vix_pct", "nifty_tr5"):
            if d[f] is None and fnum(r[f]) is not None:
                d[f] = fnum(r[f])
        if r["call_h1"] not in calls or fnum(r["r_oc"]) is None or r["ticker"] in NOT_INTRADAY:
            continue
        sgn = -1 if side == "SELL" else 1
        sig = fnum(r["sigma_d"], 0.02)
        hi, lo = fnum(r["hi_oc"], 0.0), fnum(r["lo_oc"], 0.0)
        ret = sgn * fnum(r["r_oc"]) - COST
        # SL-M disaster stop at 2.5 sigma against the position, filled at the stop
        adverse = hi if side == "SELL" else -lo
        ret_stop = (-STOP_SIGMA * sig - COST) if adverse >= STOP_SIGMA * sig else ret
        d["cands"].append({
            "t": r["ticker"], "drv": r["lead_driver"] or "?", "sec": r["sector"] or "?", "kind": r["kind"],
            "net": fnum(r["net"]), "vel": fnum(r["velocity"]), "conf": fnum(r["lead_conf"], 0.5),
            "n_items": fnum(r["n_items"], 0), "pubs": fnum(r["publishers"], 0), "edge": fnum(r["edge_h1"], 0),
            "pup": fnum(r["pup_h1"], 0.5), "sig": sig, "stale": fnum(r["stale"], 0), "age": fnum(r["lead_age_h"], 12),
            "jev": fnum(r["jev_moves"], 0), "nev": fnum(r["n_events"], 1), "gsig": fnum(r["gap_sig"], 0),
            "psig": fnum(r["pre_sig"], 0), "conflicted": fnum(r["conflicted"], 0),
            "r_oc": fnum(r["r_oc"]) * (1 if side == "SELL" else -1),  # pool convention: short return = -r_oc
            "ret": ret, "ret_stop": ret_stop, "stopped": adverse >= STOP_SIGMA * sig,
        })
    return dict(sorted(days.items()))


def tstat(x):
    return pool.tstat(x)


def summ(x):
    return {"avg_day_pct": round(st.mean(x) * 100, 3), "t": round(tstat(x), 2),
            "traded_days": sum(1 for v in x if v != 0), "days": len(x)}


def passes(day, p):
    if p["vix"] is not None and day["vix_pct"] is not None and day["vix_pct"] > p["vix"]:
        return False
    if p["ngap"] is not None and day["ngap"] is not None and day["ngap"] > p["ngap"]:
        return False
    if p["trend"] is not None and day["nifty_tr5"] is not None and day["nifty_tr5"] > p["trend"]:
        return False
    return True


def day_ret(day, p, score=None, keep=None, stop=False, k=None):
    """One day's average return under rule p; candidates ranked by `score` (default news velocity)."""
    if not day["cands"] or not passes(day, p):
        return 0.0, []
    sel = [c for c in day["cands"] if abs(c["net"]) >= p["min_net"] and (keep is None or keep(c))]
    sel = sorted(sel, key=(score or (lambda c: -(c["vel"] or 0))))[: (k or min(p["k"], pool.K_CAP))]
    if not sel:
        return 0.0, []
    f = "ret_stop" if stop else "ret"
    return sum(c[f] for c in sel) / len(sel), sel


def monthly_rules(days):
    """The rule FIOS would have used each month (pool.pick on the days before it)."""
    out = {}
    for m in sorted({d[:7] for d in days if d[:7] >= START}):
        out[m] = pool.pick(days, m)["rule"]
    return out


# ───────────────────────── scorecards ─────────────────────────

class Card:
    """Shrunk running mean of past candidate results per key (story type, sector or stock).
    k0 pseudo-trades at the prior (the all-candidate mean so far); optional half-life in trading days."""

    def __init__(self, keyf, k0=20, half=None):
        self.keyf, self.k0, self.half = keyf, k0, half
        self.s, self.n = defaultdict(float), defaultdict(float)
        self.S, self.N = 0.0, 0.0

    def decay(self):
        if self.half:
            f = 0.5 ** (1 / self.half)
            for k in self.s:
                self.s[k] *= f
                self.n[k] *= f
            self.S *= f
            self.N *= f

    def add(self, cands, p_floor=0.3):
        self.decay()
        for c in cands:
            if abs(c["net"]) < p_floor:
                continue
            k = self.keyf(c)
            self.s[k] += c["ret"]
            self.n[k] += 1
            self.S += c["ret"]
            self.N += 1

    def post(self, c):
        prior = self.S / self.N if self.N else 0.0
        k = self.keyf(c)
        return (self.s[k] + self.k0 * prior) / (self.n[k] + self.k0), self.n[k]


def run_card(days, rules, keyf, mode, k0=20, half=None, thr=0.0, stop=False):
    card = Card(keyf, k0, half)
    ser, log = [], []
    for d, day in days.items():
        if d[:7] >= START:
            p = rules[d[:7]]
            if mode == "mute":
                r, sel = day_ret(day, p, keep=lambda c: card.post(c)[0] > thr, stop=stop)
            else:  # tilt: velocity scaled by up to x2 / x0 by the key's shrunk past mean (+-0.5% = full tilt)
                r, sel = day_ret(day, p, score=lambda c: -(c["vel"] or 0) * (1 + max(-1, min(1, card.post(c)[0] / 0.005))),
                                 stop=stop)
            ser.append(r)
        card.add(day["cands"])  # learn after the close
    top = sorted(((k, card.s[k] / card.n[k], card.n[k]) for k in card.n if card.n[k] >= 10), key=lambda x: x[1])
    log = [{"key": k, "avg_pct": round(m * 100, 3), "n": round(n, 1)} for k, m, n in top]
    return ser, log


# ───────────────────────── daily-retrained models ─────────────────────────

def feats(c, day, drv_list, sec_list):
    v = [abs(c["net"]), c["vel"] or 0, c["conf"], math.log1p(c["n_items"]), math.log1p(c["pubs"]), c["edge"], c["pup"],
         c["sig"], c["stale"], min(c["age"], 48) / 48, c["jev"], c["nev"], c["gsig"], c["psig"], c["conflicted"],
         1.0 if c["kind"] == "direct" else 0.0,
         day["vix_pct"] if day["vix_pct"] is not None else 0.5, day["ngap"] or 0.0, day["nifty_tr5"] or 0.0]
    v += [1.0 if c["drv"] == x else 0.0 for x in drv_list]
    v += [1.0 if c["sec"] == x else 0.0 for x in sec_list]
    return v


def run_ml(days, rules, kind="ridge", use_filters=True, thr=0.0, retrain_every=1, stop=False, min_net=0.3):
    from sklearn.ensemble import GradientBoostingRegressor
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler

    allc = [c for day in days.values() for c in day["cands"]]
    drv_list = sorted({c["drv"] for c in allc if sum(1 for x in allc if x["drv"] == c["drv"]) >= 20})
    sec_list = sorted({c["sec"] for c in allc})
    X, y = [], []
    model, scaler, since = None, None, retrain_every
    ser = []
    for d, day in days.items():
        if d[:7] >= START:
            if model is None or since >= retrain_every:
                Xa = np.array(X)
                scaler = StandardScaler().fit(Xa)
                if kind == "ridge":
                    model = Ridge(alpha=50.0).fit(scaler.transform(Xa), np.array(y))
                else:
                    model = GradientBoostingRegressor(n_estimators=120, max_depth=2, learning_rate=0.05, subsample=0.8,
                                                      min_samples_leaf=40, random_state=0).fit(scaler.transform(Xa), np.array(y))
                since = 0
            since += 1
            p = rules[d[:7]] if use_filters else {"min_net": min_net, "k": 5, "vix": None, "ngap": None, "trend": None}
            cs = [c for c in day["cands"] if abs(c["net"]) >= p["min_net"]]
            if cs and passes(day, p):
                pred = model.predict(scaler.transform(np.array([feats(c, day, drv_list, sec_list) for c in cs])))
                pr = {id(c): v for c, v in zip(cs, pred)}
                r, _ = day_ret(day, p, score=lambda c: -pr.get(id(c), -1), keep=lambda c: pr.get(id(c), -1) > thr, stop=stop)
            else:
                r = 0.0
            ser.append(r)
        for c in day["cands"]:  # learn after the close
            if abs(c["net"]) >= 0.3:
                X.append(feats(c, day, drv_list, sec_list))
                y.append(c["ret"])
    return ser


def paired(a, b):
    diff = [x - y for x, y in zip(a, b)]
    return {"diff_pct": round(st.mean(diff) * 100, 3), "t_diff": round(tstat(diff), 2)}


def guard(days, cur, alt, look=60):
    """Each month run whichever series did better over the previous `look` evaluated days."""
    ev = [d for d in days if d[:7] >= START]
    out, used = [], []
    for i, d in enumerate(ev):
        if i == 0 or d[:7] != ev[i - 1][:7]:
            j0 = max(0, i - look)
            pick_alt = i > 20 and sum(alt[j0:i]) > sum(cur[j0:i])
        out.append(alt[i] if pick_alt else cur[i])
        used.append(pick_alt)
    return out, sum(used)


def diagnose(days, rules):
    """Where the current rule makes and loses money (Mar-Dec, its own picks)."""
    by = defaultdict(lambda: defaultdict(list))
    stops = []
    for d, day in days.items():
        if d[:7] < START:
            continue
        _, sel = day_ret(day, rules[d[:7]])
        for c in sel:
            by["story"][c["drv"]].append(c["ret"])
            by["sector"][c["sec"]].append(c["ret"])
            by["signal"]["|net| 0.3-0.5" if abs(c["net"]) < 0.5 else "|net| 0.5-0.8" if abs(c["net"]) < 0.8 else "|net| >= 0.8"].append(c["ret"])
            by["kind"][c["kind"]].append(c["ret"])
            by["weekday"][["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][__import__("datetime").date.fromisoformat(d).weekday()]].append(c["ret"])
            stops.append((c["ret"], c["ret_stop"], c["stopped"]))
    out = {g: sorted(({"key": k, "n": len(v), "avg_pct": round(st.mean(v) * 100, 3), "win": round(sum(x > 0 for x in v) / len(v), 2),
                       "t": round(tstat(v), 2)} for k, v in m.items()), key=lambda r: -r["n"]) for g, m in by.items()}
    out["stops"] = {"trades": len(stops), "stopped": sum(s[2] for s in stops),
                    "avg_no_stop_pct": round(st.mean(s[0] for s in stops) * 100, 3),
                    "avg_with_stop_pct": round(st.mean(s[1] for s in stops) * 100, 3)}
    return out


def main():
    days = load("SELL")
    rules = monthly_rules(days)
    ev = [d for d in days if d[:7] >= START]
    res: dict = {"window": f"{ev[0]} .. {ev[-1]} ({len(ev)} days)", "variants": {}}
    V = res["variants"]

    cur = [day_ret(days[d], rules[d[:7]])[0] for d in ev]
    V["current (monthly re-pick, top 5)"] = summ(cur)
    V["current, with 2.5-sigma stop"] = summ([day_ret(days[d], rules[d[:7]], stop=True)[0] for d in ev])

    # daily re-pick of the same grid
    dly = []
    for d in ev:
        p = pool.pick(days, d)["rule"]
        dly.append(day_ret(days[d], p)[0])
    V["daily re-pick of the grid"] = {**summ(dly), **paired(dly, cur)}

    learners = {}
    for name, keyf in (("story", lambda c: c["drv"]), ("sector", lambda c: c["sec"]), ("stock", lambda c: c["t"]),
                       ("story x sector", lambda c: (c["drv"], c["sec"]))):
        for mode in ("mute", "tilt"):
            for half in (None, 60):
                ser, log = run_card(days, rules, keyf, mode, half=half)
                key = f"{name} scorecard, {mode}{'' if half is None else ', half-life 60d'}"
                V[key] = {**summ(ser), **paired(ser, cur)}
                learners[key] = ser
                if mode == "mute" and half is None:
                    res.setdefault("scorecards_end_of_year", {})[name] = log[:6] + log[-6:]
    for k0 in (5, 50):
        ser, _ = run_card(days, rules, lambda c: c["drv"], "mute", k0=k0)
        V[f"story scorecard, mute, prior weight {k0}"] = {**summ(ser), **paired(ser, cur)}
        learners[f"story scorecard, mute, prior weight {k0}"] = ser

    for kind in ("ridge", "gbm"):
        for filt in (True, False):
            ser = run_ml(days, rules, kind, use_filters=filt)
            key = f"{kind} model retrained daily, {'with' if filt else 'without'} the calm-market filters"
            V[key] = {**summ(ser), **paired(ser, cur)}
            learners[key] = ser

    best = max(learners, key=lambda k: tstat(learners[k]))
    g, months_alt = guard(days, cur, learners[best])
    V[f"guard: current vs '{best}', monthly, 60-day lookback"] = {**summ(g), **paired(g, cur), "days_on_learner": months_alt}

    # long side: would a daily-retrained model find money in FIOS's BUY calls?
    bdays = load("BUY")
    for d in bdays:
        bdays[d]["ngap"] = days.get(d, {}).get("ngap", bdays[d]["ngap"])
    bev = [d for d in bdays if d[:7] >= START]
    plain_buy = [day_ret(bdays[d], {"min_net": 0.3, "k": 5, "vix": 0.66, "ngap": None, "trend": None})[0] for d in bev]
    V["BUY calls, top 5 by velocity, calm days (long side, reference)"] = summ(plain_buy)
    brules = {m: {"min_net": 0.3, "k": 5, "vix": 0.66, "ngap": None, "trend": None} for m in rules}
    V["BUY calls, ridge model retrained daily"] = summ(run_ml(bdays, brules, "ridge", use_filters=True))

    res["diagnosis_current_rule"] = diagnose(days, rules)
    res["best_learner"] = best
    res["n_variants_tested"] = len(V)
    (ROOT / "reports/bt_learning.json").write_text(json.dumps(res, indent=1, default=str))
    w = max(len(k) for k in V)
    for k, v in V.items():
        extra = f"  vs current {v['diff_pct']:+.3f} (t {v['t_diff']})" if "diff_pct" in v else ""
        print(f"{k:<{w}}  {v['avg_day_pct']:+.3f}%/day  t {v['t']:5.2f}  traded {v['traded_days']:3d}{extra}")


if __name__ == "__main__":
    main()
