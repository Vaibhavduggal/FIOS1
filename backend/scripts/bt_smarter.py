"""Final research pass before real money (analysis only: FIOS is not changed by this script).

Everything runs through the live system as it trades today (monthly rule re-pick, frozen copy,
sector-memory learner, monthly guard; app.signals.pool), on the backtest year, scored from March 2026.
Each idea decides month by month from earlier months only (walk-forward), so no result peeks ahead.

R0  Is Jev pulling its weight?  The same system on the candidates built WITHOUT Jev's headline weights
    (bt_rows variant "base") vs WITH them (variant "jevsoft", what FIOS runs).
R1  Driver veto.  Each month, leave out shorts whose lead news driver lost money on all earlier days
    (at least 20 cases and t <= -1.5). Would have caught "US Fed / US yields" if it is real.
R2  Jev floor.  Each month, pick a floor on Jev's "moves Indian stocks" probability (0, .2, .3, .4, .5)
    from what each floor earned on earlier days; leave out shorts below it.

Pre-registered bar to propose a change: better on the whole system, paired t >= 2 on the daily
difference, and better in both halves of the scored period. A permutation (same number of random
candidates left out, 500 times) checks the gain is not just from trading fewer names.
"""

from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.signals import pool  # noqa: E402

OUT = ROOT / "reports" / "bt_smarter.json"
COST = pool.COST


def load_rows() -> dict[str, dict[tuple[str, str], dict]]:
    out: dict[str, dict] = {}
    for r in csv.DictReader(open(ROOT / "reports" / "bt_rows.csv")):
        out.setdefault(r["variant"], {})[(r["day"], r["ticker"])] = r
    return out


def seed_from(rows: dict[tuple[str, str], dict], like: dict) -> dict:
    """Pool days (same market context as the shipped seed) with candidates from one variant's rows."""
    days = {d: {**v, "cands": []} for d, v in like.items()}
    for (d, t), r in rows.items():
        if d in days and r["call_h1"] in ("SELL", "STRONG SELL") and r["r_oc"] not in (None, ""):
            v = r.get("velocity")
            days[d]["cands"].append({"t": t, "net": round(float(r["net"]), 3),
                                     "vel": float(v) if v not in (None, "") else None, "r_oc": round(float(r["r_oc"]), 5)})
    return days


def system(days: dict) -> dict[str, float]:
    months = sorted({d[:7] for d in days if d[:7] >= pool.EVAL_START})
    rbm = {m: pool.pick(days, m)["rule"] for m in months}
    ev = {d for d in days if d[:7] >= pool.EVAL_START}
    r = pool.replay(days, rbm, ev)
    out = {}
    for m in months:
        on = pool.guard(days, m, rbm)["learner_on"]
        for d in (x for x in ev if x[:7] == m):
            out[d] = r[d][1] if on else r[d][0]
    return out


def tstat(x):
    return round(pool.tstat(x), 2) if len(x) > 2 else 0.0


def compare(base: dict[str, float], new: dict[str, float]) -> dict:
    ev = sorted(base)
    diff = [new[d] - base[d] for d in ev]
    h = len(ev) // 2
    return {"days": len(ev), "base_pct_day": round(sum(base.values()) / len(ev) * 100, 3),
            "new_pct_day": round(sum(new[d] for d in ev) / len(ev) * 100, 3),
            "diff_pct_day": round(sum(diff) / len(ev) * 100, 3), "diff_t": tstat(diff),
            "first_half_diff_pct": round(sum(diff[:h]) * 100, 2), "second_half_diff_pct": round(sum(diff[h:]) * 100, 2),
            "days_changed": sum(1 for x in diff if abs(x) > 1e-12)}


def passes(c: dict) -> bool:
    return c["diff_t"] >= 2 and c["first_half_diff_pct"] > 0 and c["second_half_diff_pct"] > 0


def main() -> None:
    rng = random.Random(11)
    rows = load_rows()
    seed = pool.seed()["days"]
    info = rows["jevsoft"]
    base_sys = system(seed)
    out: dict = {}

    # R0: Jev on vs off
    nojev = system(seed_from(rows["base"], seed))
    c = compare(nojev, base_sys)
    c["note"] = "base = candidates without Jev weights, new = with Jev (what FIOS runs)"
    out["R0_jev_vs_no_jev"] = c

    # R1: walk-forward driver veto
    def short(c, d):
        return -c["r_oc"] - COST

    def driver(d, c):
        return info[(d, c["t"])]["lead_driver"]

    vetoed_by_month: dict[str, list[str]] = {}
    filtered = {}
    for d in sorted(seed):
        m = d[:7]
        if m not in vetoed_by_month:
            past: dict[str, list[float]] = {}
            for pd, v in seed.items():
                if pd[:7] < m:
                    for cc in v["cands"]:
                        if abs(cc["net"]) >= 0.3:
                            past.setdefault(driver(pd, cc), []).append(short(cc, pd))
            vetoed_by_month[m] = sorted(k for k, xs in past.items() if len(xs) >= 20 and pool.tstat(xs) <= -1.5)
        veto = set(vetoed_by_month[m])
        filtered[d] = {**seed[d], "cands": [cc for cc in seed[d]["cands"] if driver(d, cc) not in veto]}
    r1 = system(filtered)
    c = compare(base_sys, r1)
    c["vetoed_by_month"] = {m: v for m, v in vetoed_by_month.items() if m >= pool.EVAL_START}
    n_drop = sum(len(seed[d]["cands"]) - len(filtered[d]["cands"]) for d in seed)
    allc = [(d, cc["t"]) for d, v in seed.items() for cc in v["cands"]]
    obs = sum(r1.values()) - sum(base_sys.values())
    null = []
    if n_drop:
        months = sorted({d[:7] for d in seed if d[:7] >= pool.EVAL_START})
        rbm = {m: pool.pick(seed, m)["rule"] for m in months}
        ev = set(base_sys)
        base_f = pool.replay(seed, rbm, ev)
        for _ in range(500):
            drop = set(rng.sample(allc, n_drop))
            dd = {d: {**v, "cands": [cc for cc in v["cands"] if (d, cc["t"]) not in drop]} for d, v in seed.items()}
            rf = pool.replay(dd, rbm, ev)
            null.append(sum(rf[d][0] - base_f[d][0] for d in ev))
        c["perm_p"] = round(sum(1 for x in null if x >= obs) / len(null), 3)
    c["candidates_dropped"] = n_drop
    c["passes_bar"] = passes(c)
    out["R1_driver_veto"] = c

    # R2: walk-forward Jev floor on moves_india
    floors = [0.0, 0.2, 0.3, 0.4, 0.5]

    def jm(d, cc):
        v = info[(d, cc["t"])].get("jev_moves")
        return float(v) if v not in (None, "") else 1.0

    def with_floor(f):
        return {d: {**v, "cands": [cc for cc in v["cands"] if jm(d, cc) >= f]} for d, v in seed.items()}

    per_floor = {f: system(with_floor(f)) for f in floors}
    chosen, r2 = {}, {}
    for d in sorted(base_sys):
        m = d[:7]
        if m not in chosen:
            past = {f: sum(v for dd, v in per_floor[f].items() if dd[:7] < m) for f in floors}
            chosen[m] = max(floors, key=lambda f: (round(past[f], 6), -f)) if any(dd[:7] < m for dd in base_sys) else 0.0
        r2[d] = per_floor[chosen[m]][d]
    c = compare(base_sys, r2)
    c["floor_by_month"] = chosen
    c["each_floor_pct_day"] = {str(f): round(sum(v.values()) / len(v) * 100, 3) for f, v in per_floor.items()}
    c["passes_bar"] = passes(c)
    out["R2_jev_floor"] = c

    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
