"""Exchange filings backtest (analysis only: FIOS is not changed by this script).

Data: one year of NSE corporate announcements (10 Dec 2025 to 10 Dec 2026) for the 165 stocks FIOS
covers, classified into codes (see reports/nse_filings_2026.tsv):
  R  results (Outcome of Board Meeting with financial results)     T  earnings-call transcript
  O  order win                                                     A  acquisition / deal
  N  negative or regulatory (orders passed, penalties, notices)    M  management exit
  CU / CD  credit rating upgrade / downgrade

Two questions, both pre-registered before looking at the results:

1. Results-day skip. Would FIOS's SELL 1D shorts do better if a stock with results out between the
   previous session's close and this session's close were left out? The whole system (monthly rule
   pick, frozen copy, sector-memory learner, monthly guard) is replayed with and without the skip.
   Permutation: drop the same number of random candidates instead, 1,000 times.

2. Filing-driven trades. Does the open-to-close move of a stock on the first session after a filing
   pay, net of costs, in the pre-registered direction (O, CU long; N, M, CD short)? Against the same
   stocks on random sessions, 2,000 times, with a family-wise max-t over the five codes.
   R, A and T have no direction set in advance and are only described.

Event timing: a filing counts for session D if it came after the previous session's 15:30 close and
before D's 08:45 lock (so FIOS could have known it). Results inside D's own hours are counted for the
skip (the board-meeting date is filed days ahead, so the skip is knowable), not for the trades.
"""

from __future__ import annotations

import json
import random
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.signals import pool  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

PRICES = ROOT / "cache" / "prices"
TSV = ROOT / "reports" / "nse_filings_2026.tsv"
OUT = ROOT / "reports" / "bt_filings.json"
COST = pool.COST
DIRECTION = {"O": 1, "CU": 1, "N": -1, "M": -1, "CD": -1}
NSE_TO_T = {s.yahoo.removesuffix(".NS").removesuffix(".BO"): t for t, s in STOCK_BY_TICKER.items()}


def load_filings() -> list[tuple[str, datetime, str]]:
    rows = []
    for line in TSV.read_text().splitlines():
        sym, at, code = line.split("\t")
        rows.append((NSE_TO_T.get(sym, sym), datetime.strptime(at, "%d-%b-%Y %H:%M:%S"), code))
    return rows


def bars(t: str) -> dict[str, list[float]]:
    p = PRICES / f"{STOCK_BY_TICKER[t].yahoo if t in STOCK_BY_TICKER else t + '.NS'}.json"
    return json.loads(p.read_text()) if p.exists() else {}


def session_of(at: datetime, sessions: list[str], lock: bool) -> str | None:
    """First session D whose 08:45 lock (lock=True) or 15:30 close (lock=False) is after `at`."""
    hm = (8, 45) if lock else (15, 30)
    for s in sessions:
        d = datetime.strptime(s, "%Y-%m-%d").replace(hour=hm[0], minute=hm[1])
        if d > at:
            return s
    return None


def system(days: dict, rbm: dict | None = None) -> tuple[dict, dict]:
    """Day-by-day result of the live system on `days`: (frozen, system-with-guard), per day."""
    months = sorted({d[:7] for d in days if d[:7] >= pool.EVAL_START})
    rbm = rbm or {m: pool.pick(days, m)["rule"] for m in months}
    ev = {d for d in days if d[:7] >= pool.EVAL_START}
    r = pool.replay(days, rbm, ev)
    sysd = {}
    for m in months:
        on = pool.guard(days, m, rbm)["learner_on"]
        for d in (x for x in ev if x[:7] == m):
            sysd[d] = r[d][1] if on else r[d][0]
    return {d: r[d][0] for d in ev}, sysd


def tstat(x: list[float]) -> float:
    return round(pool.tstat(x), 2) if len(x) > 2 else 0.0


def pct(x: list[float]) -> float:
    return round(sum(x) / len(x) * 100, 3) if x else 0.0


def main() -> None:
    rng = random.Random(7)
    filings = load_filings()
    covered = {t for t, _, _ in filings}
    nifty = json.loads((PRICES / "_NSEI.json").read_text())
    sessions = sorted(nifty)
    seed = pool.seed()["days"]
    out: dict = {"filings": len(filings), "stocks_with_filings": len(covered),
                 "codes": {c: sum(1 for f in filings if f[2] == c) for c in sorted({f[2] for f in filings})}}

    # ---- 1. results-day skip ------------------------------------------------------------------
    res_day: set[tuple[str, str]] = set()  # (ticker, session) with results after prev close, by D's close
    for t, at, code in filings:
        if code == "R":
            d = session_of(at, sessions, lock=False)
            if d:
                res_day.add((t, d))
    seed_t = {c["t"] for v in seed.values() for c in v["cands"]}
    out["seed_stocks_without_filings_data"] = sorted(seed_t - covered)

    def without(drop) -> dict:
        return {d: {**v, "cands": [c for c in v["cands"] if not drop(c, d)]} for d, v in seed.items()}

    flagged = [(c["t"], d) for d, v in seed.items() for c in v["cands"] if (c["t"], d) in res_day]
    base_f, base_s = system(seed)
    skip = without(lambda c, d: (c["t"], d) in res_day)
    skip_f, skip_s = system(skip)
    ev = sorted(base_s)
    diff = [skip_s[d] - base_s[d] for d in ev]
    # what the results-day candidates the frozen copy actually shorted earned
    months = sorted({d[:7] for d in seed if d[:7] >= pool.EVAL_START})
    rbm = {m: pool.pick(seed, m)["rule"] for m in months}
    hit = [-c["r_oc"] - COST for d in ev for c in pool._pick_day(seed[d], rbm[d[:7]], None) if (c["t"], d) in res_day]
    rest = [-c["r_oc"] - COST for d in ev for c in pool._pick_day(seed[d], rbm[d[:7]], None) if (c["t"], d) not in res_day]
    # permutation: drop as many random candidates (same rule picks kept, frozen copy) and compare
    n_drop = len(flagged)
    allc = [(c["t"], d) for d, v in seed.items() for c in v["cands"]]
    obs = sum(skip_f[d] for d in ev) - sum(base_f[d] for d in ev)
    skip_fixed, _ = system(skip, rbm)
    obs_fixed = sum(skip_fixed[d] for d in ev) - sum(base_f[d] for d in ev)
    null = []
    for _ in range(1000):
        drop = set(rng.sample(allc, n_drop))
        rf = pool.replay(without(lambda c, d, s=drop: (c["t"], d) in s), rbm, set(ev))
        null.append(sum(rf[d][0] for d in ev) - sum(base_f[d] for d in ev))
    out["results_skip"] = {
        "candidates_flagged": n_drop, "candidates_total": len(allc),
        "frozen_shorts_on_results_days": {"n": len(hit), "avg_pct": pct(hit), "t": tstat(hit)},
        "frozen_shorts_other_days": {"n": len(rest), "avg_pct": pct(rest), "t": tstat(rest)},
        "system_base_pct_per_day": pct([base_s[d] for d in ev]),
        "system_skip_pct_per_day": pct([skip_s[d] for d in ev]),
        "system_diff_pct_per_day": pct(diff), "system_diff_t": tstat(diff),
        "days_changed": sum(1 for x in diff if abs(x) > 1e-12),
        "frozen_same_rules_gain_pct_total": round(obs_fixed * 100, 2),
        "frozen_repicked_gain_pct_total": round(obs * 100, 2),
        "perm_p_random_drop_beats_skip": round(sum(1 for x in null if x >= obs_fixed) / len(null), 3),
        "perm_null_median_pct_total": round(sorted(null)[len(null) // 2] * 100, 2),
    }

    # ---- 2. filing-driven trades --------------------------------------------------------------
    px = {t: bars(t) for t in covered}
    calm = {d for d, v in seed.items() if (v.get("vix_pct") or 1) <= 0.66}

    def oc(t: str, d: str) -> float | None:
        b, n = px[t].get(d), nifty.get(d)
        if not b or not n or not b[0] or not n[0]:
            return None
        return b[3] / b[0] - 1 - (n[3] / n[0] - 1)  # vs Nifty, open to close

    def gap(t: str, d: str) -> float | None:
        b = px[t]
        i = sessions.index(d)
        prev = b.get(sessions[i - 1]) if i else None
        return b[d][0] / prev[3] - 1 if prev and d in b and prev[3] else None

    events: dict[str, list[tuple[str, str]]] = {}
    for t, at, code in filings:
        d = session_of(at, sessions, lock=True)
        if d and d >= "2025-12-11" and oc(t, d) is not None:
            events.setdefault(code, []).append((t, d))
    for k in events:
        events[k] = sorted(set(events[k]))
    trades, desc = {}, {}
    for code, ev_ in sorted(events.items()):
        r = [oc(t, d) for t, d in ev_]
        g = [x for x in (gap(t, d) for t, d in ev_) if x is not None]
        desc[code] = {"n": len(r), "avg_oc_vs_nifty_pct": pct(r), "avg_abs_oc_pct": pct([abs(x) for x in r]),
                      "avg_gap_pct": pct(g), "avg_abs_gap_pct": pct([abs(x) for x in g])}
        if code in DIRECTION:
            s = DIRECTION[code]
            net = [s * x - COST for x in r]
            netc = [s * oc(t, d) - COST for t, d in ev_ if d in calm]
            trades[code] = {"side": "long" if s > 0 else "short", "n": len(net), "avg_pct": pct(net), "t": tstat(net),
                            "calm_days": {"n": len(netc), "avg_pct": pct(netc), "t": tstat(netc)}}
    # all-stock baseline |move| on a random day, to read the R / A / T rows against
    base = [oc(t, d) for t in covered for d in sessions if d >= "2025-12-11" and oc(t, d) is not None]
    out["baseline_avg_abs_oc_pct"] = pct([abs(x) for x in base])
    out["describe"] = desc
    # family-wise permutation: same stocks, random sessions
    usable = [d for d in sessions if d >= "2025-12-11"]
    obs_max = max((v["t"] for v in trades.values()), default=0)
    null_max = []
    for _ in range(2000):
        m = -9.0
        for code, v in trades.items():
            s = DIRECTION[code]
            xs = []
            for t, _d in events[code]:
                for _try in range(5):
                    x = oc(t, rng.choice(usable))
                    if x is not None:
                        xs.append(s * x - COST)
                        break
            m = max(m, pool.tstat(xs) if len(xs) > 2 else 0)
        null_max.append(m)
    for code, v in trades.items():
        v["family_p"] = round(sum(1 for x in null_max if x >= v["t"]) / len(null_max), 3)
    out["trades"] = trades
    out["family_best_t"] = obs_max
    out["family_null_t95"] = round(sorted(null_max)[int(0.95 * len(null_max))], 2)
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
