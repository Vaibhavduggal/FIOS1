"""Take-profit for the live shorts: buy back with a limit order once the price falls X below the open, instead of
holding to 15:15 (the user's question: news moves often fade later in the day; take the move while it is there).

Candidates, fixed before the run:
  T1..T4  fixed target 1%, 1.5%, 2%, 3% below the open
  S1, S2  target 1.0x, 1.5x the stock's daily sigma below the open
Daily bars only, so when the stop and the target were both touched on a day the STOP is assumed first
(pessimistic for the targets). Everything else as live: 50/50 books, 2x, 95%, -6% month stop, kill switches,
charges; the target fills at its limit price (plus the 'worse' slip in the 0.1%-worse check).
Choose on 2022-2024: end higher than holding to 15:15, worst fall not more than 1 point worse, still higher with
fills 0.1% worse. Then run ONCE on 2025-2026. Writes reports/bt_take_profit.json.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_live_split as S  # noqa: E402

DEV, TEST = ("2022-01", "2024-12"), ("2025-01", "2026-12")
CANDS = {"hold to 15:15": None, "T1 1%": ("fix", 0.01), "T2 1.5%": ("fix", 0.015), "T3 2%": ("fix", 0.02),
         "T4 3%": ("fix", 0.03), "S1 1.0 sigma": ("sig", 1.0), "S2 1.5 sigma": ("sig", 1.5)}
_orig = S.book_day


def make(tp):
    def book_day(o_list, d, sigma, cache_of, worse):
        res = []
        for (c, pc, op, ex, stopped, filled), o in zip(_orig(o_list, d, sigma, cache_of, worse), o_list):
            if tp and filled and not stopped:
                px = R.prices(cache_of[d], c["t"])
                lo = px[d][2]
                x = tp[1] if tp[0] == "fix" else tp[1] * sigma.get((d, c["t"]), 0.02)
                if lo <= op * (1 - x):
                    ex = op * (1 - x) + worse * op
            res.append((c, pc, op, ex, stopped, filled))
        return res
    return book_day


def window(books, w):
    return {b: {d: v for d, v in o.items() if w[0] <= d[:7] <= w[1]} for b, o in books.items()}


def main():
    days, sigma, cache_of, sectors = L.load()
    books = {"rule": S.rule_book(days), "learner": R.replay(days, sectors)}
    out = {}
    for name, tp in CANDS.items():
        S.book_day = make(tp)
        out[name] = {}
        for wn, w in (("dev", DEV), ("dev_worse", DEV), ("test", TEST), ("test_worse", TEST), ("all", ("2022-01", "2026-12"))):
            r = S.split(window(books, w), days, sigma, cache_of, 2.0, 0.06, 0.001 if "worse" in wn else 0.0)
            r.pop("_months", None)
            out[name][wn] = r
        print(f"{name:14s} " + "  ".join(f"{wn} {r['end_rs']:>6} dd {r['max_dd_pct']:>4}" for wn, r in out[name].items()), flush=True)
    S.book_day = _orig
    base = out["hold to 15:15"]
    for name in CANDS:
        if name == "hold to 15:15":
            continue
        dv = out[name]
        dv["passed_dev"] = (dv["dev"]["end_rs"] > base["dev"]["end_rs"] and dv["dev"]["max_dd_pct"] <= base["dev"]["max_dd_pct"] + 1
                            and dv["dev_worse"]["end_rs"] > base["dev_worse"]["end_rs"])
    Path(__file__).resolve().parent.parent.joinpath("reports", "bt_take_profit.json").write_text(json.dumps(out, indent=1))
    print({n: out[n].get("passed_dev") for n in CANDS})


if __name__ == "__main__":
    main()
