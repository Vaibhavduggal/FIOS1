"""Analyse reports/bt_intraday_rows.csv: do fresh intraday news signals pay after costs?
Every split is shown for the first and second half of the days separately: a filter only counts
if it works in both halves."""
from __future__ import annotations

import csv
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def load():
    rows = list(csv.DictReader(open(ROOT / "reports/bt_intraday_rows.csv")))
    for r in rows:
        for k in ("net", "prev_net", "moved_since_open", "moved_30m", "ret", "adverse", "vix_pct", "lead_age_min", "n_items", "price"):
            r[k] = float(r[k]) if r.get(k) not in (None, "") else None
        r["side"] = int(r["side"])
    return rows


def stats(rs):
    if not rs:
        return "n=0"
    by = {}
    for r in rs:
        by.setdefault(r["day"], []).append(r["ret"])
    x = np.array([np.mean(v) for v in by.values()])
    t = x.mean() / (x.std(ddof=1) / math.sqrt(len(x))) if len(x) > 2 and x.std(ddof=1) > 0 else 0
    hit = np.mean([r["ret"] > 0 for r in rs])
    return f"n={len(rs):4d} days={len(x):2d} avg={np.mean([r['ret'] for r in rs]) * 100:+.3f}% hit={hit:.0%} t={t:+.2f}"


def show(name, rows, f, days):
    half = days[len(days) // 2]
    sel = [r for r in rows if f(r)]
    a = [r for r in sel if r["day"] < half]
    b = [r for r in sel if r["day"] >= half]
    print(f"{name:42s} ALL {stats(sel)} | H1 {stats(a)} | H2 {stats(b)}")


def main():
    rows = load()
    if len(sys.argv) > 1:
        rows = [r for r in rows if r["kind"] == sys.argv[1]]
    days = sorted({r["day"] for r in rows})
    print(f"{len(rows)} fresh signals over {len(days)} sessions ({days[0]} .. {days[-1]})\n")
    show("all fresh signals", rows, lambda r: True, days)
    show("  longs (BUY)", rows, lambda r: r["side"] > 0, days)
    show("  shorts (SELL)", rows, lambda r: r["side"] < 0, days)
    for lo, hi in ((0.3, 0.5), (0.5, 1.0), (1.0, 9)):
        show(f"  |net| {lo}-{hi}", rows, lambda r, lo=lo, hi=hi: lo <= abs(r["net"]) < hi, days)
    show("  price NOT yet moved its way (30m <= 0)", rows, lambda r: r["moved_30m"] is not None and r["moved_30m"] <= 0, days)
    show("  price already moved its way (30m > 0)", rows, lambda r: r["moved_30m"] is not None and r["moved_30m"] > 0, days)
    show("  moved its way >0.5% in 30m (momentum)", rows, lambda r: r["moved_30m"] is not None and r["moved_30m"] > 0.005, days)
    show("  since open: against (<-0.5%)", rows, lambda r: r["moved_since_open"] < -0.005, days)
    show("  since open: with (>+0.5%)", rows, lambda r: r["moved_since_open"] > 0.005, days)
    show("  news < 60 min old", rows, lambda r: r["lead_age_min"] is not None and r["lead_age_min"] < 60, days)
    show("  news >= 60 min old", rows, lambda r: r["lead_age_min"] is not None and r["lead_age_min"] >= 60, days)
    show("  before 11:30", rows, lambda r: r["slot"] < "11:30", days)
    show("  11:30 and later", rows, lambda r: r["slot"] >= "11:30", days)
    show("  calm VIX (<=0.66)", rows, lambda r: r["vix_pct"] is not None and r["vix_pct"] <= 0.66, days)
    show("  high VIX (>0.66)", rows, lambda r: r["vix_pct"] is not None and r["vix_pct"] > 0.66, days)
    for k in sorted({r["kind"] for r in rows}):
        show(f"  kind={k}", rows, lambda r, k=k: r["kind"] == k, days)
    drivers = {}
    for r in rows:
        drivers[r["driver"]] = drivers.get(r["driver"], 0) + 1
    for d, _ in sorted(drivers.items(), key=lambda x: -x[1])[:10]:
        show(f"  driver={d[:30]}", rows, lambda r, d=d: r["driver"] == d, days)


if __name__ == "__main__":
    main()
