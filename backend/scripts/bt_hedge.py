"""Does hedging FIOS's shorts with a Nifty buy help? Analysis only (no rule change).

Same trades, fills, stops, 15:15 exit and charges as the live-split replay (bt_forward_expect.py). For every
filled short, a buy of the same rupee value in the Nifty (NIFTYBEES in practice: Nifty futures are far too big
for a Rs15k account) from the open to 15:15, after its own intraday charges plus 0.03% for the ETF's spread.

hedged = short result + Nifty open->15:15 move - hedge costs. "market part" = what shorting the Nifty alone
earned on the same days: how much of FIOS's profit was the market falling, not the stock picks.

Run: python scripts/bt_hedge.py   (writes reports/bt_hedge.json)
"""
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts")); sys.path.insert(0, str(ROOT))
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_live_split as S  # noqa: E402
from app.signals import playbook  # noqa: E402

SLICE = 15000 * 2 * 0.95 / 2 / 5
SPREAD = 0.0003
DEV, TEST = ("2022-01-01", "2024-12-31"), ("2025-01-01", "2026-12-31")


def nifty() -> dict:
    out = {}
    for c in ("cache/bt2022", "cache"):
        f = ROOT / c / "prices" / "_NSEI.json"
        if f.exists():
            for d, v in json.loads(f.read_text()).items():
                out.setdefault(d, v)
    return out


def stats(xs: list[float]) -> dict:
    n = len(xs)
    if n < 2:
        return {"n": n}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return {"n": n, "avg_pct": round(m, 3), "sd_pct": round(sd, 3), "t": round(m / (sd / math.sqrt(n)), 2),
            "win": round(sum(x > 0 for x in xs) / n, 3)}


def main() -> None:
    days, sigma, cache_of, sectors = L.load()
    nx = nifty()
    books = {"rule": S.rule_book(days), "learner": R.replay(days, sectors)}
    out = {"basis": __doc__.split("\n\n")[1].replace("\n", " "), "books": {}}
    for b, orders in books.items():
        rows = []
        for d in sorted(orders):
            if d not in nx:
                continue
            no, _, _, nc = nx[d]
            n_move = (nc + R.EXIT_1515 * no) / no - 1  # Nifty open -> ~15:15 (same close adjustment as the stocks)
            for c, pc, op, ex, stopped, filled in S.book_day(orders[d], d, sigma, cache_of, 0.0):
                qty = int(SLICE // op)
                if not filled or qty < 1:
                    continue
                v = qty * op
                short = ((op - ex) * qty - playbook.charges(v)) / v * 100
                hedge = n_move * 100 - (playbook.charges(v) / v + SPREAD) * 100
                rows.append((d, short, hedge, -n_move * 100))
        res = {}
        for name, (a, z) in (("all", ("0", "9")), ("2022-24", DEV), ("2025-26", TEST)):
            sel = [r for r in rows if a <= r[0] <= z]
            res[name] = {"unhedged": stats([r[1] for r in sel]), "hedged": stats([r[1] + r[2] for r in sel]),
                         "market_part": stats([r[3] for r in sel])}
        by_year = defaultdict(list)
        for r in rows:
            by_year[r[0][:4]].append(r)
        res["by_year"] = {y: {"unhedged": stats([r[1] for r in v])["avg_pct"], "hedged": stats([r[1] + r[2] for r in v])["avg_pct"],
                              "market_part": stats([r[3] for r in v])["avg_pct"], "n": len(v)} for y, v in sorted(by_year.items())}
        out["books"][b] = res
        print(b, json.dumps(res, indent=1))
    (ROOT / "reports" / "bt_hedge.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
