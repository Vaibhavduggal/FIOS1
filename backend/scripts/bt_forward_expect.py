"""What the forward test should look like if FIOS works as backtested: per-order result after charges for each
book (rule, learner) over the live-split replay (scripts/bt_live_split.py, 2022-today, same fills, stops, 15:15
exit and charges). The ledger compares the paper account with these numbers (ledger.forward_check).

Run: python scripts/bt_forward_expect.py   (writes reports/forward_expect.json)
"""
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_live_split as S  # noqa: E402
from app.signals import playbook  # noqa: E402

SLICE = 15000 * 2 * 0.95 / 2 / 5  # one order's value at the start: 50/50 books, 2x, 95% used, 5 a day


def main() -> None:
    days, sigma, cache_of, _ = L.load()
    books = {"rule": S.rule_book(days), "learner": R.replay(days, _)}
    out = {"basis": "live-split replay 2022-today: every filled order, after charges on a ~Rs %d order" % SLICE, "books": {}}
    for b, orders in books.items():
        pcts, placed = [], 0
        for d in sorted(orders):
            res = S.book_day(orders[d], d, sigma, cache_of, 0.0)
            for c, pc, op, ex, stopped, filled in res:
                placed += int(SLICE // op) >= 1
                qty = int(SLICE // op)
                if filled and qty >= 1:  # as live: a stock dearer than the order's money is not placed
                    pcts.append(((op - ex) * qty - playbook.charges(qty * op)) / (qty * op) * 100)
        n = len(pcts)
        mean = sum(pcts) / n
        sd = math.sqrt(sum((p - mean) ** 2 for p in pcts) / (n - 1))
        out["books"][b] = {"orders": placed, "filled": n, "fill_rate": round(n / placed, 3), "avg_pct": round(mean, 3),
                           "sd_pct": round(sd, 3), "win": round(sum(p > 0 for p in pcts) / n, 3)}
        print(b, out["books"][b])
    Path(__file__).resolve().parent.parent.joinpath("reports", "forward_expect.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
