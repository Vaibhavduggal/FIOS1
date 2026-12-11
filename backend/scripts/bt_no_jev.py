"""No Jev, no trade: what it changes (analysis only).

1. On the backtest year Jev answered every day, so the rule never fires: the system's trades and results
   must be exactly the same as before.
2. If Jev had been down on some days, FIOS without the rule would trade those days on unweighted news
   (the system built from bt_rows variant "base"); with the rule it sits them out. Random outage days
   (5%, 10%, 25% of days, 2,000 draws each) show what the rule saves or costs.
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app.signals import pool  # noqa: E402
from bt_smarter import load_rows, seed_from, system  # noqa: E402

OUT = ROOT / "reports" / "bt_no_jev.json"


def main() -> None:
    rng = random.Random(5)
    seed = pool.seed()["days"]
    with_jev = system(seed)
    no_jev = system(seed_from(load_rows()["base"], seed))
    ev = sorted(with_jev)
    nj_traded = [no_jev[d] for d in ev if no_jev[d] != 0]
    out = {"days": len(ev), "with_jev_pct_day": round(sum(with_jev.values()) / len(ev) * 100, 3),
           "unchanged_when_jev_is_up": "by construction: the block needs jev_ok False, which never happens with Jev up (tests/test_no_jev.py)",
           "no_jev_days_traded": len(nj_traded),
           "no_jev_avg_pct_per_traded_day": round(sum(nj_traded) / len(nj_traded) * 100, 3),
           "no_jev_worst_day_pct": round(min(nj_traded) * 100, 2),
           "no_jev_losing_days_share": round(sum(1 for x in nj_traded if x < 0) / len(nj_traded), 3),
           "outages": {}}
    for share in (0.05, 0.10, 0.25):
        saved, worst = [], []
        for _ in range(2000):
            down = set(rng.sample(ev, int(share * len(ev))))
            trade_anyway = [no_jev[d] if d in down else with_jev[d] for d in ev]
            sit_out = [0.0 if d in down else with_jev[d] for d in ev]
            saved.append(sum(sit_out) - sum(trade_anyway))
            worst.append(min(trade_anyway) - min(sit_out))
        saved.sort()
        out["outages"][f"{int(share * 100)}% of days"] = {
            "rule_gain_pct_total_median": round(saved[1000] * 100, 2),
            "rule_gain_pct_total_5th": round(saved[100] * 100, 2), "rule_gain_pct_total_95th": round(saved[1900] * 100, 2),
            "rule_helps_share": round(sum(1 for x in saved if x > 0) / len(saved), 3),
            "rule_costs_share": round(sum(1 for x in saved if x < 0) / len(saved), 3)}
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
