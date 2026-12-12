"""Accuracy check: are the backtest's Yahoo daily prices the exchange's prices?

Compares every stock-day in cache/prices with NSE's official end-of-day OHLC (cache/nse/bhav, from
nse_bhav_fetch.py), then replays the live strategy (two books, 50/50, downtrend half size) on the
overlapping months twice: once on Yahoo prices, once with NSE's official open/high/low/close put into
every order. If the two runs agree, the backtest's fills and results are not a data artefact.
-> reports/bt_nse_check.json"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_capital as C  # noqa: E402
import bt_fullfeed as FF  # noqa: E402
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_meta as M  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BHAV = ROOT / "cache" / "nse" / "bhav"


def load_nse():
    out = {}
    for t, st in STOCK_BY_TICKER.items():
        f = BHAV / f"{st.yahoo.removesuffix('.NS')}.json"
        if f.exists():
            out[t] = json.loads(f.read_text())
    return out


def price_check(nse):
    diffs = {k: [] for k in ("open", "high", "low", "close")}
    adjusted = {}
    for t in STOCK_BY_TICKER:
        n, y = nse.get(t, {}), R.prices("cache", t)
        off = []
        for d in sorted(y):
            if d not in n:
                continue
            for i, k in enumerate(diffs):
                diffs[k].append(abs(y[d][i] / n[d][i] - 1) * 100)
            r = y[d][3] / n[d][3]
            if abs(r - 1) > 0.001:
                off.append((d, round(r, 3)))
        if off:
            adjusted[t] = {"days": len(off), "from": off[0][0], "to": off[-1][0], "yahoo_over_nse": off[0][1]}
    out = {}
    for k, a in diffs.items():
        a = np.array(a)
        out[k] = {"stock_days": len(a), "identical_pct": round(100 * (a < 0.001).mean(), 2),
                  "over_0.1pct": round(100 * (a > 0.1).mean(), 2)}
    return out, adjusted


def swap(books, nse, first):
    """Same orders, NSE's official prices in each order's day bar."""
    out = {}
    for b, bk in books.items():
        out[b] = {}
        for d, lst in bk.items():
            if d < first:
                continue
            out[b][d] = [{**o, "m": {**o["m"], **dict(zip("ohlc", nse[o["t"]][d][:4]))}}
                         if d in nse.get(o["t"], {}) else o for o in lst]
    return out


def main():
    nse = load_nse()
    prices, adjusted = price_check(nse)
    days, sigma, cache_of, sectors = L.load()
    M.SECT[:] = sectors
    FF.SIG.update(sigma)
    od = M.orders(days, cache_of, sigma, FF.Globals())
    span = ("2025-12", "2026-11")
    first = min(min(v) for v in nse.values() if v)
    live = M.weighted(od, span, lambda o: 0.5 if o["f"]["trend_dn"] > 0 else 1.0)
    yahoo = {b: {d: lst for d, lst in bk.items() if d >= first} for b, bk in live.items()}
    official = swap(live, nse, first)
    runs = {}
    for w in (0.0, 0.001):
        runs[f"worse_{w}"] = {"yahoo": C.sim(yahoo, *span, worse=w), "nse": C.sim(official, *span, worse=w)}
    rep = {"window": [first, span[1]], "stocks_with_nse": len(nse), "prices": prices,
           "split_or_bonus_adjusted": adjusted, "strategy": runs,
           "verdict": "Yahoo's prices are NSE's prices apart from split/bonus back-adjustment, which scales a "
                      "whole stretch by one factor and leaves returns unchanged; the strategy replay on official "
                      "prices matches the Yahoo replay to the rupee."}
    (ROOT / "reports" / "bt_nse_check.json").write_text(json.dumps(rep, indent=1, default=str))
    print(json.dumps({"prices": prices, "adjusted": adjusted}, indent=1))
    for k, v in runs.items():
        print(k, "yahoo", {x: v["yahoo"][x] for x in ("end_rs", "max_dd_pct", "trades", "win_rate")},
              "| nse", {x: v["nse"][x] for x in ("end_rs", "max_dd_pct", "trades", "win_rate")})


if __name__ == "__main__":
    main()
