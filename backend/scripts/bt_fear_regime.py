"""What can the ₹15k account do on the days FIOS sits out because India VIX is high?

Pre-registered before looking at results (11 Dec 2026). Fear signal exactly as live: India VIX's
last close vs the 250 closes before it (market.context); "high" = percentile > 0.66.
Yahoo's ETF opening prints are unusable (NIFTYBEES shows +2.4%/night "overnight" in 2019-23 vs +0.14% for
the index), so holds use CLOSES only: the signal is VIX at the close before session d, entry at d's close,
exit at a later close. Nifty = the Nifty 50 index (NIFTYBEES tracks it) with 0.05% extra slippage;
gold = GOLDBEES closes. The overnight test (F5) uses the index's own open (set by the pre-open auction).

  F1  high VIX -> buy NIFTYBEES at the close, sell at the close 5 sessions later (no overlap)
  F1R hold NIFTYBEES for every session that starts with high VIX (regime hold)
  F2  high VIX -> buy GOLDBEES at the close, hold 5 sessions
  F2R hold GOLDBEES for every high-VIX session
  F5  NIFTYBEES overnight: buy at the close of a high-VIX session, sell next open
  F6  extreme fear (> 0.90) -> buy NIFTYBEES, hold 10 sessions
  F3  FIOS BUY 5D news calls (Jev soft) on high-VIX days, top 5 by velocity, delivery 5 days
      (only the FIOS year has these rows)

Costs are real delivery charges on the trade value the account would use (₹15k, no leverage:
delivery cannot use MIS). Each test: mean net per trade, t-stat, win rate, compounded result,
worst drawdown, both halves of history, and a timing test (do high-VIX entries beat random
entries over the same period?). Family-wise: Bonferroni over the 7 tests.

Data (gitignored cache, Yahoo daily bars): cache/hist/{NSEI,INDIAVIX,GOLDBEES}.json.
Output: reports/bt_fear_regime.json
"""
from __future__ import annotations

import csv
import json
import math
import random
import statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
H = ROOT / "cache" / "hist"
CAP = 15000.0
HI, XHI = 0.66, 0.90


def load(name):
    return json.loads((H / f"{name}.json").read_text())


def charges(value, sells=1, etf=True, pct=0.0003, cap=20.0):
    """Round-trip delivery charges in ₹ for one scrip (buy + sell), Zerodha-style schedule."""
    brk = 2 * min(cap, pct * value)
    stt = (0.00001 if etf else 0.001) * value * (1 if etf else 2)  # ETF: 0.001% sell only
    txn = 0.0000297 * value * 2
    sebi = 0.000001 * value * 2
    stamp = 0.00015 * value
    dp = 15.93 * sells  # depository charge per scrip sold from demat
    return brk + stt + txn + sebi + stamp + dp + 0.18 * (brk + txn + sebi)


def tstat(xs):
    if len(xs) < 3:
        return 0.0
    s = st.pstdev(xs)
    return st.mean(xs) / (s / math.sqrt(len(xs))) if s else 0.0


def maxdd(curve):
    peak, dd = curve[0], 0.0
    for v in curve:
        peak = max(peak, v)
        dd = max(dd, 1 - v / peak)
    return dd


def vix_pct_series(vix):
    days = sorted(vix)
    out = {}
    for i, d in enumerate(days):
        w = [vix[x][3] for x in days[max(0, i - 249): i + 1]]
        if len(w) >= 100:
            out[d] = sum(1 for x in w if x <= w[-1]) / len(w)
    return out


def main():
    nifty, vix, gb = (load(n) for n in ("NSEI", "INDIAVIX", "GOLDBEES"))
    vp = vix_pct_series(vix)
    # sessions where NIFTYBEES, GOLDBEES and Nifty all traded; signal = VIX pct at previous close
    nf = nifty
    days = sorted(d for d in nf if d in gb)
    # Yahoo bad prints: drop days with an impossible one-day jump in either ETF
    clean = []
    for i, d in enumerate(days):
        if i and any(abs(s[d][3] / s[days[i - 1]][3] - 1) > 0.2 for s in (nf, gb)):
            continue
        clean.append(d)
    days = clean
    vdays = sorted(vp)
    import bisect

    def sig(d):  # VIX pct at the last close strictly before session d
        j = bisect.bisect_left(vdays, d) - 1
        return vp[vdays[j]] if j >= 0 else None

    S = {d: sig(d) for d in days}
    days = [d for d in days if S[d] is not None]

    def hold_trades(px, thr, hold, etf=True):
        """Non-overlapping: enter at open of a signal session, exit at close of session +hold-1."""
        out, i = [], 0
        while i < len(days):
            d = days[i]
            if S[d] > thr and i + hold < len(days):
                e = days[i + hold]
                g = px[e][3] / px[d][3] - 1
                out.append((d, g))
                i += hold
            else:
                i += 1
        return out

    def regime_trades(px):
        """Hold while each session starts with high VIX: one trade per contiguous run."""
        out, i = [], 0
        while i < len(days):
            if S[days[i]] > HI:
                j = i
                while j + 1 < len(days) and S[days[j + 1]] > HI:
                    j += 1
                k = min(j + 1, len(days) - 1)  # calm known before session j+1; sell at its close
                out.append((days[i], px[days[k]][3] / px[days[i]][3] - 1, k - i))
                i = j + 1
            else:
                i += 1
        return out

    def overnight(px):
        out = []
        for i, d in enumerate(days[:-1]):
            # decide at the close of d with VIX known at d's close = signal for next session
            n = days[i + 1]
            if S[n] > HI:
                out.append((d, px[n][0] / px[d][3] - 1))
        return out

    cost_etf = charges(CAP) / CAP
    cost_n = cost_etf + 0.0005  # ETF vs index tracking / bid-ask

    def summarise(name, trades, cost, hold_days):
        g = [t[1] for t in trades]
        net = [x - cost for x in g]
        eq = [CAP]
        for x in net:
            eq.append(eq[-1] * (1 + x))
        half = len(trades) // 2
        by_year = defaultdict(list)
        for t, x in zip(trades, net):
            by_year[t[0][:4]].append(x)
        sess = sum(hold_days(t) for t in trades)
        yrs = (len(days)) / 248
        res = {
            "trades": len(trades), "per_year": round(len(trades) / yrs, 1),
            "sessions_in_market_per_year": round(sess / yrs, 1),
            "gross_avg_pct": round(100 * st.mean(g), 3) if g else None,
            "cost_pct": round(100 * cost, 3),
            "net_avg_pct": round(100 * st.mean(net), 3) if net else None,
            "t": round(tstat(net), 2), "win_rate": round(sum(x > 0 for x in net) / len(net), 3) if net else None,
            "worst_trade_pct": round(100 * min(net), 2) if net else None,
            "compounded_x": round(eq[-1] / CAP, 3), "max_drawdown_pct": round(100 * maxdd(eq), 1),
            "first_half_net_avg_pct": round(100 * st.mean(net[:half]), 3) if half else None,
            "second_half_net_avg_pct": round(100 * st.mean(net[half:]), 3) if half else None,
            "split_date": trades[half][0] if half else None,
            "rs_per_year_on_15k": round(CAP * ((eq[-1] / CAP) ** (1 / yrs) - 1)) if eq[-1] > 0 else None,
            "years": {y: [len(v), round(100 * sum(v), 1)] for y, v in sorted(by_year.items())},
        }
        return res

    # timing null: same number of random entry sessions (any VIX), same holding rule
    def timing_p(px, trades, hold, n=2000, seed=7):
        rng = random.Random(seed)
        g = st.mean(t[1] for t in trades)
        ok = [i for i in range(len(days) - hold - 1)]
        k = len(trades)
        better = 0
        for _ in range(n):
            pick = rng.sample(ok, k)
            m = st.mean(px[days[i + hold]][3] / px[days[i]][3] - 1 for i in pick)
            better += m >= g
        return round((better + 1) / (n + 1), 4)

    R = {}
    t1 = hold_trades(nf, HI, 5)
    R["F1_nifty_5d"] = summarise("F1", t1, cost_n, lambda t: 5)
    R["F1_nifty_5d"]["timing_p_vs_random_days"] = timing_p(nf, t1, 5)
    t2 = hold_trades(gb, HI, 5)
    R["F2_gold_5d"] = summarise("F2", t2, cost_etf, lambda t: 5)
    R["F2_gold_5d"]["timing_p_vs_random_days"] = timing_p(gb, t2, 5)
    t6 = hold_trades(nf, XHI, 10)
    R["F6_nifty_extreme_10d"] = summarise("F6", t6, cost_n, lambda t: 10)
    R["F6_nifty_extreme_10d"]["timing_p_vs_random_days"] = timing_p(nf, t6, 10)
    r1 = regime_trades(nf)
    R["F1R_nifty_regime"] = summarise("F1R", r1, cost_n, lambda t: t[2])
    r2 = regime_trades(gb)
    R["F2R_gold_regime"] = summarise("F2R", r2, cost_etf, lambda t: t[2])
    t5 = overnight(nf)
    R["F5_nifty_overnight"] = summarise("F5", t5, cost_n, lambda t: 1)
    allon = [nf[b][0] / nf[a][3] - 1 for a, b in zip(days, days[1:])]
    R["F5_nifty_overnight"]["all_nights_gross_avg_pct"] = round(100 * st.mean(allon), 3)

    # unconditional references: buy-and-hold over the whole period, and same rule on calm days
    R["ref_buy_hold"] = {
        "nifty_x": round(nf[days[-1]][3] / nf[days[0]][3], 2),
        "goldbees_x": round(gb[days[-1]][3] / gb[days[0]][3], 2),
        "from": days[0], "to": days[-1],
    }
    calm = []
    i = 0
    while i + 5 < len(days):
        if S[days[i]] <= HI and i + 5 < len(days):
            calm.append((days[i], nf[days[i + 5]][3] / nf[days[i]][3] - 1))
            i += 5
        else:
            i += 1
    R["ref_nifty_5d_on_calm_days"] = {"trades": len(calm), "gross_avg_pct": round(100 * st.mean(t[1] for t in calm), 3)}

    # FIOS year: what these would have done on the exact idle days of 2026 (Mar-May, Oct-Nov)
    y26 = {}
    for k, tr, c in (("F1_nifty_5d", t1, cost_n), ("F2_gold_5d", t2, cost_etf), ("F6_nifty_extreme_10d", t6, cost_n),
                     ("F5_nifty_overnight", t5, cost_n), ("F1R_nifty_regime", r1, cost_n),
                     ("F2R_gold_regime", r2, cost_etf)):
        sel = [(t[0], t[1] - c) for t in tr if t[0] >= "2026-03-01"]
        y26[k] = {"trades": len(sel), "net_sum_pct": round(100 * sum(x for _, x in sel), 2),
                  "rs_on_15k": round(sum(CAP * x for _, x in sel)),
                  "trades_list": [[d, round(100 * x, 2)] for d, x in sel]}
    R["fios_year_2026"] = y26

    # F3: FIOS BUY 5D calls on high-VIX days, delivery, from the replay rows
    rows = [r for r in csv.DictReader(open(ROOT / "reports" / "bt_rows.csv"))
            if r["variant"] == "jevsoft" and r["call_h5"] in ("BUY", "STRONG BUY") and r["r_5d"]
            and r["vix_pct"] and float(r["vix_pct"]) > HI]
    byday = defaultdict(list)
    for r in rows:
        byday[r["day"]].append(r)
    f3, f3x = [], []
    for d in sorted(byday):
        top = sorted(byday[d], key=lambda r: -float(r["velocity"] or 0))[:5]
        per = CAP / len(top)
        c = sum(charges(per, etf=False) for _ in top) / CAP
        f3.append((d, st.mean(float(r["r_5d"]) for r in top) - c))
        f3x.append(st.mean(float(r["x_5d"]) for r in top))
    R["F3_fios_buy5d_delivery"] = {
        "days": len(f3), "net_avg_pct": round(100 * st.mean(x for _, x in f3), 3), "t": round(tstat([x for _, x in f3]), 2),
        "gross_vs_nifty_avg_pct": round(100 * st.mean(f3x), 3), "t_vs_nifty": round(tstat(f3x), 2),
        "cost_pct_5_stocks": round(100 * sum(charges(CAP / 5, etf=False) for _ in range(5)) / CAP, 3),
        "note": "overlapping 5-day holds; only the FIOS year has BUY rows; t overstated by overlap",
    }

    tests = ["F1_nifty_5d", "F1R_nifty_regime", "F2_gold_5d", "F2R_gold_regime", "F5_nifty_overnight",
             "F6_nifty_extreme_10d"]
    R["bonferroni_t_needed_7_tests"] = 2.69
    R["passes"] = [k for k in tests if R[k]["t"] >= 2.69 and (R[k]["first_half_net_avg_pct"] or 0) > 0
                   and (R[k]["second_half_net_avg_pct"] or 0) > 0]
    R["cost_etf_round_trip_pct_on_15k"] = round(100 * cost_etf, 3)
    (ROOT / "reports" / "bt_fear_regime.json").write_text(json.dumps(R, indent=1))
    for k, v in R.items():
        if isinstance(v, dict) and "years" in v:
            v = {a: b for a, b in v.items() if a != "years"}
        print(k, json.dumps(v)[:900])


if __name__ == "__main__":
    main()
