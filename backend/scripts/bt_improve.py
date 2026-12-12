"""Candidate fixes from the 2022-25 loss breakdown, each checked on three separate periods.

The breakdown of bt_oos.py (frozen rule on 2022-25) pointed at a few places where the shorts lost.
Picking fixes from that breakdown is data mining, so a fix only counts if it helps in EACH of:
2022-23, 2024-25 (both unseen when the rule was set) and Dec 2025 - Dec 2026 (the year the rule came
from, rebuilt with the same 2-headlines-per-event Jev selection so all three are alike).

Candidates (fixed before this script was run):
  F0 frozen       today's rule, no learner (baseline)
  L  learner      F0 + Sector Memory learner, guard and catastrophe switch (what runs live)
  A  gap-down     skip the day when Nifty opens more than 0.5% down (short into a gap-down)
  B  hot market   skip the day when Nifty rose more than 2% over the last 5 sessions
  C  late         drop a stock that already moved our way by more than 1 sigma before the open
  ABC             all three

    FIOS_BT_CACHE=cache/bt2022 python scripts/bt_improve.py reports/bt_rows_2022.csv 2022-01-01:2023-12-31 2024-01-01:2025-12-31
    FIOS_BT_CACHE=cache/val2026 python scripts/bt_improve.py reports/bt_rows_val_pe2.csv 2025-12-01:2026-12-31
"""
from __future__ import annotations

import csv
import json
import sys

import bt_oos as O
from bt_oos import S, pool


def cand_filter(days, picks, gap=False, hot=False, late=False):
    out = {}
    for d, sel in picks.items():
        x = days[d]
        if gap and x.get("ngap") is not None and x["ngap"] < -0.005:
            sel = []
        if hot and x.get("nifty_tr5") is not None and x["nifty_tr5"] > 0.02:
            sel = []
        if late:
            sel = [c for c in sel if not (c["row"].get("pre_sig") not in (None, "") and float(c["row"]["pre_sig"]) > 1)]
        out[d] = sel
    return out


def main(rows_path, ranges):
    rows = list(csv.DictReader(open(rows_path)))
    dj_all = O.build_days(rows, "jevsoft")
    sigma = {(r["day"], r["ticker"]): float(r["sigma_d"]) for r in rows
             if r["variant"] == "jevsoft" and r["sigma_d"] not in ("", None)}
    res = {}
    for rg in ranges:
        a, b = rg.split(":")
        dj = {d: x for d, x in dj_all.items() if a <= d <= b}
        p0 = O.picks_fixed(dj, O.FROZEN)
        real_pick, real_start = pool.pick, pool.EVAL_START
        pool.EVAL_START = min(dj)[:7]
        pool.pick = lambda days, before=None: {"rule": dict(O.FROZEN), "past_t": 0.0}
        pl = O.S.picks_by_day({d: {k: v for k, v in x.items() if k != "universe"} for d, x in dj.items()})
        pool.pick, pool.EVAL_START = real_pick, real_start
        cands = {
            "F0_frozen": p0,
            "L_learner": {d: pl.get(d, []) for d in dj},
            "A_gapdown": cand_filter(dj, p0, gap=True),
            "B_hot": cand_filter(dj, p0, hot=True),
            "C_late": cand_filter(dj, p0, late=True),
            "ABC": cand_filter(dj, p0, gap=True, hot=True, late=True),
        }
        out = {}
        for k, p in cands.items():
            s = O.summ(O.series(dj, p))
            r = S.run(p, sigma, True, False)
            e0, s0 = S.EXIT_1515, S.STOP_SLIP
            S.EXIT_1515, S.STOP_SLIP = e0 + 0.001, 0.003
            rw = S.run(p, sigma, True, False)
            S.EXIT_1515, S.STOP_SLIP = e0, s0
            out[k] = {"avg_day_pct": s["avg_day_pct"], "t": s["t"], "traded_days": s["traded_days"],
                      "end_rs": r["end_rs"], "max_dd_pct": r["max_drawdown_pct"], "worse_fills_end_rs": rw["end_rs"],
                      "trades": r["trades"]}
            print(rg, k, json.dumps(out[k]), flush=True)
        res[rg] = out
    return res


if __name__ == "__main__":
    out = main(sys.argv[1], sys.argv[2:])
    tag = "_".join(r[:4] + r[11:15] for r in sys.argv[2:])
    (O.ROOT / "reports" / f"bt_improve_{tag}.json").write_text(json.dumps(out, indent=1))
