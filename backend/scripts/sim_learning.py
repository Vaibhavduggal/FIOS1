"""Simulation of the proposed self-learning FIOS (points 1-4), run on the past year. FIOS itself is untouched:
this script only reads reports/bt_rows.csv through scripts/bt_learning.py.

The system, exactly as it would run live:
  1. Background learning: after every close, every SELL candidate of the day (traded, cut by the top-5
     limit, or on a day the calm-market filter blocked) updates a track record per sector.
  2. Gentle re-ranking: next morning the day's candidates are ranked by news velocity x (1 + tilt), where
     tilt = the sector's shrunk past average / FULL_TILT, clipped to [-1, +1]. Nothing is removed.
  3. Frozen copy and guard: the current rule (monthly re-pick, top 5 by velocity) runs alongside on paper.
     On the first trading day of each month, the learner trades that month only if it beat the frozen copy
     over the previous LOOKBACK trading days; otherwise the frozen copy trades.
  4. Hard limits, asserted every day: same calm-market filters and signal floor as the frozen rule, shorts
     only, at most 5 stocks. And a plain-English log of what changed each month.

Settings fixed before the run (not tuned on it): sector key, prior weight 20, full tilt at +-0.5%, 60-day
lookback. The neighbourhood grid at the end is a stability check, not a search.

    python scripts/sim_learning.py   -> reports/sim_learning.json
"""
from __future__ import annotations

import json
import random
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bt_learning as bl  # noqa: E402
from app.signals import pool  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
K0, FULL_TILT, LOOKBACK, LEVERAGE, CAPITAL = 20, 0.005, 60, 3.0, 15_000


class SectorMemory:
    """Point 1: the background learner. Shrunk running mean of after-cost short results per sector."""

    def __init__(self, k0=K0, keyf=lambda c: c["sec"]):
        self.k0, self.keyf = k0, keyf
        self.s, self.n = defaultdict(float), defaultdict(int)
        self.S, self.N = 0.0, 0

    def learn(self, cands, floor=0.3):
        for c in cands:
            if abs(c["net"]) >= floor:
                k = self.keyf(c)
                self.s[k] += c["ret"]
                self.n[k] += 1
                self.S += c["ret"]
                self.N += 1

    def mean(self, key):
        prior = self.S / self.N if self.N else 0.0
        return (self.s[key] + self.k0 * prior) / (self.n[key] + self.k0)

    def tilt(self, c, full=FULL_TILT):
        return max(-1.0, min(1.0, self.mean(self.keyf(c)) / full))

    def snapshot(self):
        return {k: (round(self.mean(k) * 100, 3), self.n[k]) for k in self.n}


def picks(day, rule, score):
    """Hard limits live here: same filters and floor as the frozen rule, shorts only, at most 5."""
    if not day["cands"] or not bl.passes(day, rule):
        return []
    sel = sorted((c for c in day["cands"] if abs(c["net"]) >= rule["min_net"]), key=score)[: min(rule["k"], pool.K_CAP)]
    assert len(sel) <= pool.K_CAP and all(abs(c["net"]) >= rule["min_net"] for c in sel)
    return sel


def avg(sel, stop):
    f = "ret_stop" if stop else "ret"
    return sum(c[f] for c in sel) / len(sel) if sel else 0.0


def simulate(days, rules, k0=K0, full=FULL_TILT, look=LOOKBACK, stop=True, keyf=lambda c: c["sec"], log=False):
    mem = SectorMemory(k0, keyf)
    ev = [d for d in days if d[:7] >= bl.START]
    frozen, learned, system, on_learner, entries = [], [], [], [], []
    use_learner = False
    for d, day in days.items():
        if d[:7] >= bl.START:
            i = len(frozen)
            if i == 0 or d[:7] != ev[i - 1][:7]:  # point 3: monthly guard decision
                j0 = max(0, i - look)
                was = use_learner
                use_learner = i >= 20 and sum(learned[j0:i]) > sum(frozen[j0:i])
                if log:
                    snap = sorted(mem.snapshot().items(), key=lambda kv: kv[1][0])
                    worst = ", ".join(f"{k} {v[0]:+.2f}% ({v[1]} trades)" for k, v in snap[:2] if v[1] >= 10)
                    best = ", ".join(f"{k} {v[0]:+.2f}% ({v[1]} trades)" for k, v in snap[::-1][:2] if v[1] >= 10)
                    lr, fr = sum(learned[j0:i]) * 100, sum(frozen[j0:i]) * 100
                    entries.append({"month": d[:7], "trading": "learner" if use_learner else "frozen copy",
                                    "text": (f"{d[:7]}: {'learner' if use_learner else 'frozen copy'} trades this month"
                                             f"{' (switched)' if was != use_learner else ''}. Last {min(look, i)} days: learner "
                                             f"{lr:+.2f}%, frozen {fr:+.2f}% (sum of daily returns). Least trusted: {worst or 'nothing yet'}. "
                                             f"Most trusted: {best or 'nothing yet'}.")})
            rule = rules[d[:7]]
            f_sel = picks(day, rule, lambda c: -(c["vel"] or 0))
            l_sel = picks(day, rule, lambda c: -(c["vel"] or 0) * (1 + mem.tilt(c, full)))
            frozen.append(avg(f_sel, stop))
            learned.append(avg(l_sel, stop))
            system.append(learned[-1] if use_learner else frozen[-1])
            on_learner.append(use_learner)
        mem.learn(day["cands"])  # point 1: after the close
    return {"frozen": frozen, "learned": learned, "system": system, "on_learner": on_learner, "log": entries,
            "end_memory": mem.snapshot(), "days": ev}


def equity(series):
    eq, peak, dd, path = CAPITAL, CAPITAL, 0.0, []
    for r in series:
        eq *= 1 + LEVERAGE * r
        peak = max(peak, eq)
        dd = max(dd, 1 - eq / peak)
        path.append(eq)
    return {"final_rs": round(eq), "max_drawdown_pct": round(dd * 100, 1)}


def monthly(days, *series):
    out = defaultdict(lambda: [0.0] * len(series))
    for i, d in enumerate(days):
        for j, s in enumerate(series):
            out[d[:7]][j] += s[i]
    return {m: [round(x * 100, 2) for x in v] for m, v in sorted(out.items())}


def main():
    days = bl.load("SELL")
    rules = bl.monthly_rules(days)
    sim = simulate(days, rules, log=True)
    F, L, S = sim["frozen"], sim["learned"], sim["system"]
    res = {"settings": {"key": "sector", "prior_weight": K0, "full_tilt_pct": FULL_TILT * 100, "lookback_days": LOOKBACK,
                        "stop": "2.5 sigma SL-M", "costs": "full intraday charges (pool.COST)", "window": f"{sim['days'][0]} .. {sim['days'][-1]}"}}
    res["results"] = {
        "frozen copy (today's FIOS)": {**bl.summ(F), **equity(F)},
        "learner alone": {**bl.summ(L), **bl.paired(L, F), **equity(L)},
        "full system (learner + guard)": {**bl.summ(S), **bl.paired(S, F), **equity(S), "days_on_learner": sum(sim["on_learner"])},
    }
    res["months"] = {"columns": ["frozen %", "learner %", "system %"], "rows": monthly(sim["days"], F, L, S)}
    res["months_learner_beat_frozen"] = sum(1 for v in res["months"]["rows"].values() if v[1] > v[0])
    res["months_learner_lost_to_frozen"] = sum(1 for v in res["months"]["rows"].values() if v[1] < v[0])
    half = len(F) // 2
    res["halves_system_minus_frozen_pct_per_day"] = [round(st.mean([s - f for s, f in zip(S[:half], F[:half])]) * 100, 3),
                                                     round(st.mean([s - f for s, f in zip(S[half:], F[half:])]) * 100, 3)]
    diff_days = sum(1 for a, b in zip(L, F) if abs(a - b) > 1e-12)
    res["days_learner_picked_differently"] = diff_days

    # placebo: the same system with random sector labels per stock (same number of groups)
    secs = sorted({c["sec"] for d in days.values() for c in d["cands"]})
    ticks = sorted({c["t"] for d in days.values() for c in d["cands"]})
    rng, plc = random.Random(11), []
    for _ in range(300):
        lab = {t: rng.choice(secs) for t in ticks}
        p = simulate(days, rules, keyf=lambda c, lab=lab: lab[c["t"]])
        plc.append(st.mean([s - f for s, f in zip(p["system"], p["frozen"])]))
    real = st.mean([s - f for s, f in zip(S, F)])
    res["placebo_random_sectors"] = {"runs": 300, "real_gain_pct_per_day": round(real * 100, 3),
                                     "placebo_mean": round(st.mean(plc) * 100, 3), "placebo_95th": round(sorted(plc)[284] * 100, 3),
                                     "p_value": round(sum(x >= real for x in plc) / len(plc), 3)}

    # stability: neighbouring settings (reported, never used to choose)
    grid = []
    for k0 in (10, 20, 40):
        for full in (0.0025, 0.005, 0.01):
            for look in (40, 60, 90):
                s = simulate(days, rules, k0=k0, full=full, look=look)
                grid.append({"prior_weight": k0, "full_tilt_pct": full * 100, "lookback": look,
                             "system_gain_pct_per_day": round(st.mean([a - b for a, b in zip(s["system"], s["frozen"])]) * 100, 3),
                             "learner_gain_pct_per_day": round(st.mean([a - b for a, b in zip(s["learned"], s["frozen"])]) * 100, 3)})
    res["stability_grid"] = grid
    res["stability_summary"] = {"settings": len(grid), "system_gain_positive": sum(g["system_gain_pct_per_day"] > 0 for g in grid),
                                "min": min(g["system_gain_pct_per_day"] for g in grid), "max": max(g["system_gain_pct_per_day"] for g in grid)}

    # cold start vs warm start: live FIOS would start with the whole backtest year in memory
    res["log"] = sim["log"]
    res["end_memory_by_sector"] = dict(sorted(sim["end_memory"].items(), key=lambda kv: kv[1][0]))
    (ROOT / "reports/sim_learning.json").write_text(json.dumps(res, indent=1))
    for k, v in res["results"].items():
        print(f"{k:<32} {v['avg_day_pct']:+.3f}%/day t {v['t']:.2f}  ₹15,000 -> ₹{v['final_rs']:,} (max drawdown {v['max_drawdown_pct']}%)"
              + (f"  vs frozen {v['diff_pct']:+.3f} (t {v['t_diff']})" if "diff_pct" in v else ""))
    print("days on learner", res["results"]["full system (learner + guard)"]["days_on_learner"], "of", len(F),
          "| learner picked differently on", diff_days, "days")
    print("months learner beat / lost to frozen:", res["months_learner_beat_frozen"], "/", res["months_learner_lost_to_frozen"])
    print("halves (system - frozen, %/day):", res["halves_system_minus_frozen_pct_per_day"])
    print("placebo:", res["placebo_random_sectors"])
    print("stability:", res["stability_summary"])
    for m, v in res["months"]["rows"].items():
        print("  ", m, v)
    for e in res["log"]:
        print("  LOG", e["text"])
    print("end memory:", res["end_memory_by_sector"])


if __name__ == "__main__":
    main()
