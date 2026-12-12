"""Is the live split a lucky setting? Neighbouring choices of rule share, month stop and per-book kill switch at 2x
(scripts/bt_live_split.py machinery, live-code replay Jul 2022 -> Dec 2026)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_live_split as SP  # noqa: E402

days, sigma, cache_of, sectors = L.load()
books = {"rule": SP.rule_book(days), "learner": R.replay(days, sectors)}
out = {}
for share in (0.3, 0.4, 0.5, 0.6, 0.7):
    for cap in (0.04, 0.06, 0.08, None):
        r = SP.split(books, days, sigma, cache_of, 2.0, cap, 0.0, {"rule": share, "learner": 1 - share})
        k = f"rule share {share} | month stop {cap}"
        out[k] = {x: r[x] for x in ("end_rs", "max_dd_pct", "months_up", "median_month_pct", "worst_month_pct", "by_year_pct")}
        print(f"{k:34s} end {r['end_rs']:>6} dd {r['max_dd_pct']:>5} up {r['months_up']} med {r['median_month_pct']:>5} worst {r['worst_month_pct']:>6} {r['by_year_pct']}", flush=True)
(Path(__file__).resolve().parent.parent / "reports" / "bt_live_sensitivity.json").write_text(json.dumps(out, indent=1))
