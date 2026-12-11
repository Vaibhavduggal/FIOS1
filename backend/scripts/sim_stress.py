"""Stress the real-world replay (sim_real_year.py) for the ways real life differs from a backtest.

Same ₹15k account, same days, same picks, same charges and kill switch; then:
  worse_fills   every buy-back 0.1% worse than measured, stops filled 0.3% beyond the trigger
  missed_days   you miss 15% of trading days at random (late, ill, app down, Jev down): 500 random runs
  both          worse fills + missed days
  no_jev        the worst case for hindsight in Jev's historical answers: the same system on the
                candidates built WITHOUT Jev (if Jev's backtest answers were leaked, this is the truth)

    python scripts/sim_stress.py -> reports/sim_stress.json
"""
from __future__ import annotations

import csv
import json
import random
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import sim_real_year as S  # noqa: E402
from app.signals import pool  # noqa: E402
import bt_smarter  # noqa: E402

KEEP = ("end_rs", "return_pct", "max_drawdown_pct", "trades", "win_rate", "worst_day_rs", "charges_rs", "months_rs")


def short(r):
    return {k: r[k] for k in KEEP}


def mc(picks, sigma, n=500, miss=0.15, seed=5):
    rng = random.Random(seed)
    ends, dds = [], []
    for _ in range(n):
        p = {d: (v if rng.random() > miss else []) for d, v in picks.items()}
        r = S.run(p, sigma, True, False)
        ends.append(r["end_rs"])
        dds.append(r["max_drawdown_pct"])
    ends.sort()
    return {"runs": n, "median_end_rs": ends[n // 2], "p5_end_rs": ends[n // 20], "p95_end_rs": ends[-n // 20],
            "worst_end_rs": ends[0], "share_losing_money": round(sum(e < S.START_CAPITAL for e in ends) / n, 3),
            "median_max_dd_pct": st.median(dds)}


def main():
    seed = pool.seed()["days"]
    sigma = {(r["day"], r["ticker"]): float(r["sigma_d"]) for r in csv.DictReader(open(ROOT / "reports" / "bt_rows.csv"))
             if r["variant"] == "jevsoft" and r["sigma_d"] not in ("", None)}
    picks = S.picks_by_day(seed)
    out = {"as_live": short(S.run(picks, sigma, True, False)), "missed_days_15pct": mc(picks, sigma)}
    e0, s0 = S.EXIT_1515, S.STOP_SLIP
    S.EXIT_1515, S.STOP_SLIP = e0 + 0.001, 0.003
    out["worse_fills"] = short(S.run(picks, sigma, True, False))
    out["worse_fills_and_missed_days"] = mc(picks, sigma)
    S.EXIT_1515, S.STOP_SLIP = e0, s0
    rows = bt_smarter.load_rows()
    nojev = S.picks_by_day(bt_smarter.seed_from(rows["base"], seed))
    out["no_jev_worst_case_hindsight"] = short(S.run(nojev, sigma, True, False))
    (ROOT / "reports" / "sim_stress.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
