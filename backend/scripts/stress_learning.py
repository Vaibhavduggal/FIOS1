"""Stress tests for the self-learning FIOS design (scripts/sim_learning.py) before it is built.

  1. Outcome permutation: the learner learns from shuffled results (each day's after-cost returns shuffled
     among that day's candidates, so day effects stay and stock-specific information is destroyed). Trading
     is still scored on real returns. If shuffled learning does as well, the "learning" is noise.
  2. How much worse can it get: every rolling 20 / 60 trading-day window, system minus frozen.
  3. A fast kill switch on top of the monthly guard: while the learner trades, if it trails the frozen copy
     (both run every day on paper) by more than KILL in the month so far, the frozen copy takes over for the
     rest of the month.
  4. Start-date robustness: the evaluation started in each month from Mar to Aug.
  5. The days the learner picked differently: how often it was right.

    python scripts/stress_learning.py   -> reports/stress_learning.json
"""
from __future__ import annotations

import json
import random
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bt_learning as bl  # noqa: E402
import sim_learning as sl  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
KILL = 0.01  # 1% (sum of daily returns) behind the frozen copy within a month


def with_kill(days_list, frozen, learned, on_learner, kill=KILL):
    out, month, gap, killed, n_kills = [], None, 0.0, False, 0
    for d, f, l, on in zip(days_list, frozen, learned, on_learner):
        if d[:7] != month:
            month, gap, killed = d[:7], 0.0, False
        use = on and not killed
        out.append(l if use else f)
        if on and not killed:
            gap += l - f
            if gap < -kill:
                killed, n_kills = True, n_kills + 1
    return out, n_kills


def rolling(diff, w):
    xs = [sum(diff[i:i + w]) for i in range(0, len(diff) - w + 1)]
    return {"windows": len(xs), "negative": sum(x < -1e-12 for x in xs), "worst_pct": round(min(xs) * 100, 2),
            "best_pct": round(max(xs) * 100, 2)}


def main():
    days = bl.load("SELL")
    rules = bl.monthly_rules(days)
    base = sl.simulate(days, rules)
    F, L, S, on, ev = base["frozen"], base["learned"], base["system"], base["on_learner"], base["days"]
    gain = st.mean([s - f for s, f in zip(S, F)])
    lgain = st.mean([x - f for x, f in zip(L, F)])
    res = {"real": {"system_gain_pct_per_day": round(gain * 100, 3), "learner_gain_pct_per_day": round(lgain * 100, 3)}}

    # 1. outcome permutation
    rng = random.Random(5)
    perm_sys, perm_lrn = [], []
    for _ in range(300):
        shuf = {}
        for d, day in days.items():
            rets = [c["ret"] for c in day["cands"]]
            rng.shuffle(rets)
            shuf[d] = {**day, "cands": [{**c, "learn_ret": r} for c, r in zip(day["cands"], rets)]}
        p = simulate_learning_from(shuf, rules)
        perm_sys.append(st.mean([s - f for s, f in zip(p["system"], p["frozen"])]))
        perm_lrn.append(st.mean([x - f for x, f in zip(p["learned"], p["frozen"])]))
    res["outcome_permutation"] = {
        "runs": 300,
        "system": {"perm_mean_pct": round(st.mean(perm_sys) * 100, 3), "perm_95th_pct": round(sorted(perm_sys)[284] * 100, 3),
                   "p_value": round(sum(x >= gain for x in perm_sys) / 300, 3)},
        "learner": {"perm_mean_pct": round(st.mean(perm_lrn) * 100, 3), "perm_95th_pct": round(sorted(perm_lrn)[284] * 100, 3),
                    "p_value": round(sum(x >= lgain for x in perm_lrn) / 300, 3)},
    }

    # 2. rolling worst case, with and without the kill switch
    diff = [s - f for s, f in zip(S, F)]
    K, n_k = with_kill(ev, F, L, on)
    kdiff = [k - f for k, f in zip(K, F)]
    res["rolling_vs_frozen"] = {"system": {"20d": rolling(diff, 20), "60d": rolling(diff, 60)},
                                "system_with_kill_switch": {"20d": rolling(kdiff, 20), "60d": rolling(kdiff, 60)},
                                "learner_alone": {"20d": rolling([x - f for x, f in zip(L, F)], 20),
                                                  "60d": rolling([x - f for x, f in zip(L, F)], 60)}}
    res["kill_switch"] = {"threshold_pct": KILL * 100, "times_fired": n_k, **bl.summ(K), **bl.paired(K, F),
                          **sl.equity(K)}
    res["frozen"] = {**bl.summ(F), **sl.equity(F)}
    res["system"] = {**bl.summ(S), **sl.equity(S)}

    # 4. start-date robustness (memory still learns from the start; only the scored window moves)
    starts = {}
    for m in ("2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08"):
        idx = [i for i, d in enumerate(ev) if d[:7] >= m]
        starts[m] = round(st.mean([K[i] - F[i] for i in idx]) * 100, 3)
    res["gain_by_start_month_with_kill_pct_per_day"] = starts

    # 5. the days the learner picked differently
    dd = [(d, l - f) for d, l, f in zip(ev, L, F) if abs(l - f) > 1e-12]
    res["different_days"] = {"n": len(dd), "learner_better": sum(x > 0 for _, x in dd), "learner_worse": sum(x < 0 for _, x in dd),
                             "avg_pct": round(st.mean(x for _, x in dd) * 100, 3), "worst_day_pct": round(min(x for _, x in dd) * 100, 2),
                             "best_day_pct": round(max(x for _, x in dd) * 100, 2)}
    (ROOT / "reports/stress_learning.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))


def simulate_learning_from(days, rules):
    """sim_learning.simulate, but the memory learns from c['learn_ret'] (shuffled) instead of c['ret']."""
    orig = sl.SectorMemory.learn

    def learn(self, cands, floor=0.3):
        orig(self, [{**c, "ret": c["learn_ret"]} for c in cands], floor)

    sl.SectorMemory.learn = learn
    try:
        return sl.simulate(days, rules)
    finally:
        sl.SectorMemory.learn = orig


if __name__ == "__main__":
    main()
