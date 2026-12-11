"""Last check before real money (analysis only: FIOS is not changed by this script).

On the live system as it trades (monthly rule re-pick, frozen copy, sector-memory learner, monthly
guard; app.signals.pool), scored on the backtest year from March 2026:

A  What to expect. Block bootstrap (5-day blocks, 10,000 paths) of the system's real daily results
   into the next 1, 3 and 6 months on a Rs 15,000 account at 3x with the 95% margin buffer,
   compounding: chance of being up, typical result, bad case (5th percentile), worst drawdown.
   Again with half the average edge taken off every traded day, because live results usually fall short of a backtest.
B  Costs. Extra slippage per round trip (0.05%, 0.10%, 0.20% on top of the 0.136% already charged):
   where does the edge disappear?
C  Month by month: how many losing months a trader should expect to sit through.
D  Two sizing ideas never tested before, pre-registered with the same bar as bt_smarter.py
   (paired t >= 2 on the daily difference, better in both halves):
   D1  size each short by its signal strength |net| instead of equally;
   D2  hold 3 shorts instead of 5 (more concentrated).
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.signals import pool  # noqa: E402

OUT = ROOT / "reports" / "bt_final.json"
CAPITAL, LEV, USE = 15000.0, 3.0, 0.95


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


def bootstrap(daily: list[float], horizon: int, n: int = 10000, block: int = 5, seed: int = 3) -> dict:
    rng = random.Random(seed)
    ends, dds = [], []
    for _ in range(n):
        eq, peak, dd, path = CAPITAL, CAPITAL, 0.0, []
        while len(path) < horizon:
            i = rng.randrange(len(daily) - block + 1)
            path += daily[i:i + block]
        for r in path[:horizon]:
            eq *= 1 + LEV * USE * r
            peak = max(peak, eq)
            dd = max(dd, 1 - eq / peak)
        ends.append(eq - CAPITAL)
        dds.append(dd)
    ends.sort()
    dds.sort()
    q = lambda xs, p: xs[int(p * (len(xs) - 1))]  # noqa: E731
    return {"p_up": round(sum(1 for x in ends if x > 0) / n, 3), "median_rs": round(q(ends, 0.5)),
            "bad_case_5pct_rs": round(q(ends, 0.05)), "good_case_95pct_rs": round(q(ends, 0.95)),
            "median_worst_drawdown_pct": round(q(dds, 0.5) * 100, 1), "bad_worst_drawdown_pct": round(q(dds, 0.95) * 100, 1)}


def compare(base: dict, new: dict) -> dict:
    ev = sorted(base)
    diff = [new[d] - base[d] for d in ev]
    h = len(ev) // 2
    c = {"base_pct_day": round(sum(base.values()) / len(ev) * 100, 3),
         "new_pct_day": round(sum(new[d] for d in ev) / len(ev) * 100, 3),
         "diff_pct_day": round(sum(diff) / len(ev) * 100, 3), "diff_t": tstat(diff),
         "first_half_diff_pct": round(sum(diff[:h]) * 100, 2), "second_half_diff_pct": round(sum(diff[h:]) * 100, 2)}
    c["passes_bar"] = c["diff_t"] >= 2 and c["first_half_diff_pct"] > 0 and c["second_half_diff_pct"] > 0
    return c


def main() -> None:
    seed = pool.seed()["days"]
    base = system(seed)
    ev = sorted(base)
    daily = [base[d] for d in ev]
    out: dict = {"scored_days": len(ev), "period": [ev[0], ev[-1]],
                 "avg_pct_day": round(sum(daily) / len(daily) * 100, 3), "t": tstat(daily),
                 "days_traded": sum(1 for x in daily if x != 0),
                 "win_days_of_traded": round(sum(1 for x in daily if x > 0) / max(1, sum(1 for x in daily if x != 0)), 3)}

    # A: forecast
    traded = [x for x in daily if x != 0]
    cut = sum(traded) / len(traded) / 2  # take half the average edge off every traded day
    half = [x - cut if x != 0 else 0.0 for x in daily]
    out["forecast"] = {f"{m}m": {"backtest_edge": bootstrap(daily, n_), "half_edge": bootstrap(half, n_)}
                       for m, n_ in ((1, 21), (3, 63), (6, 126))}

    # B: extra costs
    cost0 = pool.COST
    out["extra_cost"] = {}
    for extra in (0.0005, 0.001, 0.002):
        pool.COST = cost0 + extra
        s = system(seed)
        x = [s[d] for d in ev]
        out["extra_cost"][f"+{extra * 100:.2f}%"] = {"avg_pct_day": round(sum(x) / len(x) * 100, 3), "t": tstat(x)}
    pool.COST = cost0

    # C: months
    months: dict[str, float] = {}
    for d in ev:
        months[d[:7]] = months.get(d[:7], 0.0) + base[d]
    out["months_pct"] = {m: round(v * 100, 2) for m, v in months.items()}
    out["losing_months"] = sum(1 for v in months.values() if v < 0)

    # D1: size by |net|
    avg0 = pool._avg

    def weighted(sel):
        if not sel:
            return 0.0
        w = [abs(c["net"]) for c in sel]
        return sum(wi * (-c["r_oc"] - pool.COST) for wi, c in zip(w, sel)) / sum(w)

    pool._avg = weighted
    out["D1_size_by_strength"] = compare(base, system(seed))
    pool._avg = avg0

    # D2: 3 shorts instead of 5
    k0 = pool.K_CAP
    pool.K_CAP = 3
    out["D2_three_shorts"] = compare(base, system(seed))
    pool.K_CAP = k0

    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
