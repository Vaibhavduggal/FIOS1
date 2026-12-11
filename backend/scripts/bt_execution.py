"""Real-world execution check for FIOS's shorts (analysis only).

1. Exit. The backtest scores each short from the official open to the official close (the close is the
   15:00-15:30 average). In real life the position is squared off at 15:15. Using 5-minute bars
   (Sep 15 - Dec 8 2026) for every short the live system took, compare the 15:15 price with the close.
2. Entry. Orders placed in the 09:00-09:08 pre-open auction fill at the auction price, which is the
   official open the backtest uses, so entry slippage is ~0. The first 5-minute bar shows what a
   market order placed at 09:15 instead would have cost.
3. Charges. Exact Indian intraday (MIS) charges on FIOS's real trade size, for a broker charging
   0.03% capped at Rs 20 per order vs a flat Rs 20 per order, against the 0.136% the backtest charges.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.signals import pool  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
OUT = ROOT / "reports" / "bt_execution.json"


def bars5(t: str) -> dict[str, list]:
    p = ROOT / "cache" / "intraday" / f"{STOCK_BY_TICKER[t].yahoo}.json"
    if not p.exists():
        return {}
    out: dict[str, list] = {}
    for ts, o, h, lo, c in json.loads(p.read_text()):
        t_ = datetime.fromtimestamp(ts, IST)
        out.setdefault(t_.strftime("%Y-%m-%d"), []).append((t_.strftime("%H:%M"), o, h, lo, c))
    return out


def charges(value: float, flat: bool) -> dict:
    """Round trip of one MIS short of `value` rupees (sell at open, buy back at 15:15), 2026 rates."""
    brk_side = 20.0 if flat else min(20.0, 0.0003 * value)
    brk = 2 * brk_side
    stt = 0.00025 * value                 # intraday STT: 0.025% on the sell side
    txn = 0.0000297 * 2 * value           # NSE transaction charge
    sebi = 0.000001 * 2 * value           # Rs 10 per crore
    stamp = 0.00003 * value               # 0.003% on the buy side
    gst = 0.18 * (brk + txn + sebi)
    tot = brk + stt + txn + sebi + stamp + gst
    return {"rs": round(tot, 2), "pct": round(tot / value * 100, 3)}


def main() -> None:
    seed = pool.seed()["days"]
    months = sorted({d[:7] for d in seed if d[:7] >= pool.EVAL_START})
    rbm = {m: pool.pick(seed, m)["rule"] for m in months}
    cache: dict[str, dict] = {}
    exit_gap, entry_gap, n_days = [], [], set()
    for d in sorted(seed):
        if d < "2026-09-15" or d[:7] not in rbm:
            continue
        for c in pool._pick_day(seed[d], rbm[d[:7]], None):
            b = cache.setdefault(c["t"], bars5(c["t"])).get(d)
            daily = json.loads((ROOT / "cache" / "prices" / f"{STOCK_BY_TICKER[c['t']].yahoo}.json").read_text()).get(d)
            if not b or not daily:
                continue
            at1515 = next((x[4] for x in b if x[0] == "15:10"), None)  # close of the 15:10-15:15 bar
            first = next((x[4] for x in b if x[0] == "09:15"), None)
            o, cl = daily[0], daily[3]
            if at1515:
                # short: real P&L uses the 15:15 buy-back instead of the close; + = the real exit was better
                exit_gap.append((cl - at1515) / o)
                n_days.add(d)
            if first:
                entry_gap.append((first - o) / o)  # short entered at 09:20 instead of the auction: + = better
    avg = lambda x: round(sum(x) / len(x) * 100, 3) if x else None  # noqa: E731
    per_trade = 8364  # Monday's plan: Rs 14,674 x 3 x 0.95 / 5
    out = {
        "exit_1515_vs_close": {"n": len(exit_gap), "days": len(n_days), "avg_pct": avg(exit_gap),
                               "t": round(pool.tstat(exit_gap), 2) if len(exit_gap) > 2 else None,
                               "avg_abs_pct": avg([abs(x) for x in exit_gap]),
                               "note": "+ means squaring off at 15:15 did better than the close the backtest used"},
        "entry_0920_market_vs_auction": {"n": len(entry_gap), "avg_pct": avg(entry_gap),
                                         "avg_abs_pct": avg([abs(x) for x in entry_gap]),
                                         "note": "+ means waiting for 09:20 would have shorted higher than the auction"},
        "charges": {f"Rs {v:,}": {"pct_capped_0.03": charges(v, False), "flat_rs20": charges(v, True)}
                    for v in (5000, per_trade, 15000, 25000)},
        "backtest_cost_pct": round(pool.COST * 100, 3),
    }
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
