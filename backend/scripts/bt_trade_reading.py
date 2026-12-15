"""Check a change to how FIOS reads US-India trade headlines (the us_trade_india driver) against the backtest.

1. Reads every cached headline 2022-2026 (cache/gdelt_days, cache/bt2022/gdelt_days) with the driver as it is
   in git HEAD and as it is in the working tree, and lists the headlines whose direction changes.
2. On the trading days those headlines feed (that day and the next session), drops the candidates the driver
   led and replays the live split (both books, 2x, -6% month stop), as the bar for any rule change: end higher,
   worst fall not more than 1 point worse, still higher with fills 0.1% worse. Dropping the led candidates is
   an approximation (their net would change, not always vanish); FIOS picks the next stocks as live would.

Run from backend/: python scripts/bt_trade_reading.py
Result for the "done deal" rule (Dec 2026): 1 day changes; Rs 26,848 -> Rs 27,192, worst fall 15.6% both,
fills 0.1% worse Rs 17,970 -> Rs 18,098.
"""
import collections
import glob
import gzip
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts")); sys.path.insert(0, str(ROOT))
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_live_split as S  # noqa: E402
from app.signals.drivers import DRIVERS  # noqa: E402


def old_driver():
    src = subprocess.run(["git", "show", "HEAD:backend/app/signals/drivers.py"], cwd=ROOT, capture_output=True,
                         text=True, check=True).stdout
    f = Path(tempfile.mkdtemp()) / "old_drivers.py"
    f.write_text(src)
    spec = importlib.util.spec_from_file_location("old_drivers", f)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["old_drivers"] = mod
    spec.loader.exec_module(mod)
    return next(d for d in mod.DRIVERS if d.id == "us_trade_india")


def direction(d, text):
    ms = [i for p, i in d.compiled() if p.search(text)]
    if not ms:
        return 0
    s = sum(ms)
    return (1 if s > 0 else -1) if s else (0 if any(ms) else 1)


def main():
    old, new = old_driver(), next(d for d in DRIVERS if d.id == "us_trade_india")
    changed = collections.defaultdict(list)
    for f in sorted(glob.glob(str(ROOT / "cache/gdelt_days/*.json.gz")) + glob.glob(str(ROOT / "cache/bt2022/gdelt_days/*.json.gz"))):
        day = json.loads(gzip.open(f).read())
        for it in day.get("items", []):
            text = " ".join(x for x in (it.get("title"), it.get("text")) if x)
            a, b = direction(old, text), direction(new, text)
            if a != b:
                changed[day["day"]].append((a, b, (it.get("title") or "")[:110]))
    print(f"days with a changed reading: {len(changed)}, headlines: {sum(map(len, changed.values()))}")
    for d in sorted(changed):
        for a, b, t in changed[d][:3]:
            print(f"  {d} {a:+d} -> {b:+d} | {t}")
    days, sigma, cache_of, sectors = L.load()
    order = sorted(days)
    hit = set()
    for d in changed:
        nxt = [x for x in order if x >= d][:2]
        hit.update(nxt)
    fixed = {d: {**v, "cands": [c for c in v["cands"] if not (d in hit and c.get("driver") == "us_trade_india")]}
             for d, v in days.items()}
    for name, dd in (("before", days), ("after", fixed)):
        books = {"rule": S.rule_book(dd), "learner": R.replay(dd, sectors)}
        a = S.split(books, dd, sigma, cache_of, 2.0, 0.06, 0.0)
        w = S.split(books, dd, sigma, cache_of, 2.0, 0.06, 0.001)
        print(f"{name:7s} end {a['end_rs']} worst fall {a['max_dd_pct']}% | fills 0.1% worse: end {w['end_rs']} "
              f"worst fall {w['max_dd_pct']}% | {a['by_year_pct']}")


if __name__ == "__main__":
    main()
