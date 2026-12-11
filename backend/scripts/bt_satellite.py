"""Can satellites make FIOS more accurate? (analysis only)

FIOS's biggest money-maker is shorting on Middle East / crude news (about 1,200 of the year's SELL
candidates). IMF PortWatch measures, from satellite ship tracking, how much oil actually leaves the Gulf
ports inside Hormuz each day. Pre-registered idea: a Middle East / crude short is more reliable when the
satellites show supply really falling, so leave those shorts out on days when Gulf tanker exports are at
or above normal.

Signal on trading day D (honest about PortWatch's ~1-week publishing delay): average daily Gulf export
volume over the 7 days ending D-7, vs the 90 days ending D-7. Below 0 = supply down.

Bar to propose it (same as bt_smarter.py): whole live system better, paired t >= 2, better in both halves.
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app.signals import pool  # noqa: E402
from bt_smarter import compare, passes, system  # noqa: E402

OUT = ROOT / "reports" / "bt_satellite.json"
OIL = {"middle_east", "crude_oil"}


def flow_signal(series: dict[str, float], d: str, lag: int = 7) -> float | None:
    end = date.fromisoformat(d) - timedelta(days=lag)
    win = lambda n: [series.get((end - timedelta(days=i)).isoformat()) for i in range(n)]  # noqa: E731
    a, b = [x for x in win(7) if x is not None], [x for x in win(90) if x is not None]  # 0 = no exports (real)
    if len(a) < 5 or len(b) < 60 or sum(b) <= 0:
        return None
    return sum(a) / len(a) / (sum(b) / len(b)) - 1


def main() -> None:
    flows = json.loads((ROOT / "cache" / "oil_flows.json").read_text())["gulf_inside"]
    info = {(r["day"], r["ticker"]): r for r in csv.DictReader(open(ROOT / "reports" / "bt_rows.csv"))
            if r["variant"] == "jevsoft"}
    seed = pool.seed()["days"]
    sig = {d: flow_signal(flows, d) for d in seed}
    out: dict = {"days_with_signal": sum(1 for v in sig.values() if v is not None),
                 "days_supply_down": sum(1 for v in sig.values() if v is not None and v < 0)}

    # description: Middle East / crude shorts (signal floor 0.3, calm days) by what the satellites showed
    groups: dict[str, list[float]] = {"supply_down": [], "supply_normal_or_up": [], "other_drivers": []}
    for d, v in seed.items():
        if (v.get("vix_pct") or 1) > 0.66:
            continue
        for c in v["cands"]:
            if abs(c["net"]) < 0.3:
                continue
            x = -c["r_oc"] - pool.COST
            if info[(d, c["t"])]["lead_driver"] not in OIL:
                groups["other_drivers"].append(x)
            elif sig[d] is not None:
                groups["supply_down" if sig[d] < 0 else "supply_normal_or_up"].append(x)
    out["oil_shorts_by_satellite"] = {k: {"n": len(x), "avg_pct": round(sum(x) / len(x) * 100, 3),
                                          "t": round(pool.tstat(x), 2)} for k, x in groups.items() if x}

    # the pre-registered change, on the whole live system
    base = system(seed)
    filt = {d: {**v, "cands": [c for c in v["cands"] if not (info[(d, c["t"])]["lead_driver"] in OIL
                                                              and sig[d] is not None and sig[d] >= 0)]}
            for d, v in seed.items()}
    c = compare(base, system(filt))
    c["passes_bar"] = passes(c)
    out["drop_oil_shorts_when_supply_normal"] = c
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
