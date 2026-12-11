"""Is there a strategy for the days FIOS sits out (India VIX above its 66th percentile of the past year)?

Backtest only; FIOS is untouched. Ten ideas, fixed before the run, on every high-fear day of Dec 2025 -
Dec 2026 (entry at the open, exit at the close, full intraday charges, 0 on days a strategy has no trade):

  H1  the calm-market rule unchanged: short the 5 fastest-news SELL calls          (reference)
  H2  short only the 2 fastest-news SELL calls
  H3  short only the strongest SELL calls (|signal| >= 0.8), top 3 by velocity
  H4  fade panic: BUY the SELL-call stocks that already gapped down > 1 sigma at the open (top 3 by gap)
  H5  fade euphoria: SHORT the BUY-call stocks that gapped up > 1 sigma (top 3 by gap)
  H6  buy the 5 fastest-news BUY calls (relief rallies)
  H7  short the 5 fastest-news SELL calls only on days Nifty opens up > 0.3% (fade the bounce)
  H8  short the 5 fastest-news SELL calls with direct exposure only
  H9  market-neutral pair: short the top 3 SELL calls and buy the top 3 BUY calls
  H10 the H1 shorts with a Nifty ETF long of equal size (informational: removes the market's move)

Test: for each idea, mean daily return and t. Family-wise permutation (1,000 runs): every idea's picks are
replaced by the same number of random stocks from that day's universe, same direction; the best t among
the ten ideas in each run forms the null. An idea is a find only if its t beats 95% of those maxima.
Also the two halves of the high-fear days separately.

    python scripts/bt_high_fear.py   -> reports/bt_high_fear.json
"""
from __future__ import annotations

import csv
import json
import random
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.signals import pool  # noqa: E402
from app.signals.universe import NOT_INTRADAY  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
COST = pool.COST
VIX_CUT = 0.66


def f(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def load():
    nx = json.loads((ROOT / "cache/prices/_NSEI.json").read_text())
    nd = sorted(nx)
    nifty = {nd[i]: {"gap": nx[nd[i]][0] / nx[nd[i - 1]][3] - 1, "oc": nx[nd[i]][3] / nx[nd[i]][0] - 1}
             for i in range(1, len(nd))}
    days: dict[str, dict] = {}
    for r in csv.DictReader(open(ROOT / "reports/bt_rows.csv")):
        if r["variant"] != "jevsoft" or r["ticker"] in NOT_INTRADAY or f(r["r_oc"]) is None:
            continue
        d = days.setdefault(r["day"], {"rows": [], "vix_pct": None, "nifty": nifty.get(r["day"])})
        if d["vix_pct"] is None and f(r["vix_pct"]) is not None:
            d["vix_pct"] = f(r["vix_pct"])
        roc, rcc, sig = f(r["r_oc"]), f(r["r_cc"]), f(r["sigma_d"], 0.02)
        gap = (1 + rcc) / (1 + roc) - 1 if rcc is not None else 0.0
        d["rows"].append({"t": r["ticker"], "call": r["call_h1"], "net": f(r["net"], 0), "vel": f(r["velocity"], 0) or 0,
                          "kind": r["kind"], "roc": roc, "gap_sig": gap / sig if sig else 0.0})
    return {d: v for d, v in sorted(days.items()) if v["vix_pct"] is not None and v["vix_pct"] > VIX_CUT and v["nifty"]}


SELL = ("SELL", "STRONG SELL")
BUY = ("BUY", "STRONG BUY")


def legs(day):
    """Each idea's legs for the day: list of (rows, side) with side -1 short / +1 long."""
    rows = day["rows"]
    sells = sorted([x for x in rows if x["call"] in SELL and abs(x["net"]) >= 0.3], key=lambda x: -x["vel"])
    buys = sorted([x for x in rows if x["call"] in BUY and abs(x["net"]) >= 0.3], key=lambda x: -x["vel"])
    ngap = day["nifty"]["gap"]
    return {
        "H1": [(sells[:5], -1)],
        "H2": [(sells[:2], -1)],
        "H3": [([x for x in sells if abs(x["net"]) >= 0.8][:3], -1)],
        "H4": [(sorted([x for x in rows if x["call"] in SELL and x["gap_sig"] < -1], key=lambda x: x["gap_sig"])[:3], +1)],
        "H5": [(sorted([x for x in rows if x["call"] in BUY and x["gap_sig"] > 1], key=lambda x: -x["gap_sig"])[:3], -1)],
        "H6": [(buys[:5], +1)],
        "H7": [(sells[:5] if ngap > 0.003 else [], -1)],
        "H8": [([x for x in sells if x["kind"] == "direct"][:5], -1)],
        "H9": [(sells[:3], -1), (buys[:3], +1)] if sells[:3] and buys[:3] else [([], -1)],
        "H10": [(sells[:5], -1)],
    }


def day_ret(day, name, lg):
    trades = [(x["roc"], s) for rows, s in lg for x in rows]
    if not trades:
        return 0.0
    r = sum(s * roc - COST for roc, s in trades) / len(trades)
    if name == "H10":  # equal-size Nifty long beside the shorts (ETF, MIS): adds Nifty's open->close, one more cost
        r = (r + day["nifty"]["oc"] - COST) / 2
    return r


def tstat(x):
    return pool.tstat(x)


def run(days, rng=None):
    out = {}
    for d, day in days.items():
        for name, lg in legs(day).items():
            if rng is not None:  # null: same number of random stocks, same sides
                pool_rows = day["rows"]
                lg = [(rng.sample(pool_rows, len(rows)) if rows else [], s) for rows, s in lg]
            out.setdefault(name, []).append(day_ret(day, name, lg))
    return out


def main():
    days = load()
    real = run(days)
    half = len(days) // 2
    res = {"high_fear_days": len(days), "first": next(iter(days)), "last": list(days)[-1], "ideas": {}}
    for k, v in real.items():
        tr = [x for x in v if x != 0]
        res["ideas"][k] = {"avg_day_pct": round(st.mean(v) * 100, 3), "t": round(tstat(v), 2), "traded_days": len(tr),
                           "per_traded_day_pct": round(st.mean(tr) * 100, 3) if tr else None,
                           "halves_pct": [round(st.mean(v[:half]) * 100, 3), round(st.mean(v[half:]) * 100, 3)]}
    rng = random.Random(3)
    maxima = []
    for _ in range(1000):
        perm = run(days, rng)
        maxima.append(max(tstat(v) for v in perm.values()))
    maxima.sort()
    res["family_wise_null"] = {"runs": 1000, "max_t_95th": round(maxima[949], 2), "max_t_99th": round(maxima[989], 2)}
    for k, v in res["ideas"].items():
        v["family_p"] = round(sum(m >= v["t"] for m in maxima) / len(maxima), 3)
    (ROOT / "reports/bt_high_fear.json").write_text(json.dumps(res, indent=1))
    print(f"{res['high_fear_days']} high-fear days ({res['first']} .. {res['last']}); family-wise 95th pct of best random t: "
          f"{res['family_wise_null']['max_t_95th']}")
    for k, v in res["ideas"].items():
        print(f"{k:<4} {v['avg_day_pct']:+.3f}%/day  t {v['t']:+.2f}  traded {v['traded_days']:3d}  per trade-day "
              f"{v['per_traded_day_pct'] if v['per_traded_day_pct'] is not None else '-':>7}  halves {v['halves_pct']}  family p {v['family_p']}")


if __name__ == "__main__":
    main()
