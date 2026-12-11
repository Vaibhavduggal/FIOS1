"""Real-world replay of today's FIOS over the past year (analysis only).

A trader with Rs 15,000 follows the FIOS plan every trading day from 2 Mar 2026 (the first month the rules
are picked from earlier months only) to 9 Dec 2026, on the year's replayed news (GDELT + Jev, as the live
system builds it) and real NSE prices:

* the day's shorts: monthly rule re-pick, frozen copy vs sector-memory learner with the monthly guard and the
  in-month catastrophe switch (app.signals.pool), at most 5 names; VIX / Nifty-gap filters as live
* sizing as playbook.capital_plan: equity x 3 x 95% split equally, whole shares at yesterday's close,
  a stock whose one share costs more than its slice is skipped
* fills: the pre-open auction = the official open; SL-M disaster stop at max(2.5 sigma, 1%) above the
  fill, filled 0.1% worse when hit; otherwise bought back at 15:15 (the close + 0.047%, measured in
  scripts/bt_execution.py)
* charges: exact NSE intraday charges at 0.03% capped at Rs 20 an order (playbook.charges)
* kill switch: shown when fewer than 9 of the last 20 trades won; run both obeying and ignoring it
* equity compounds; the next day's size uses the new balance

Variants tested against the same days (fixes considered):
  realloc  a skipped stock's slice is shared among the affordable ones instead of left idle
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.signals import playbook, pool  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

OUT = ROOT / "reports" / "sim_real_year.json"
import os  # noqa: E402
PRICES = ROOT / os.getenv("FIOS_BT_CACHE", "cache") / "prices"  # another period's cache (scripts/bt_oos.py)
START_CAPITAL, LEV, USE = 15000.0, 3.0, 0.95
EXIT_1515 = 0.00047   # squaring off at 15:15 vs the close (bt_execution.py)
STOP_SLIP = 0.001     # SL-M fills a little beyond the trigger


def prices(t: str) -> dict[str, list[float]]:
    return json.loads((PRICES / f"{STOCK_BY_TICKER[t].yahoo}.json").read_text())


def picks_by_day(seed: dict) -> dict[str, list[dict]]:
    """What the live system would have shorted each scored day (frozen or learner, guard, catastrophe)."""
    months = sorted({d[:7] for d in seed if d[:7] >= pool.EVAL_START})
    rbm = {m: pool.pick(seed, m)["rule"] for m in months}
    on = {m: pool.guard(seed, m, rbm)["learner_on"] for m in months}
    mem, out, gap, cur, killed = pool.Memory(), {}, 0.0, None, False
    for d in sorted(seed):
        m = d[:7]
        if m >= pool.EVAL_START:
            if m != cur:
                cur, gap, killed = m, 0.0, False
            p = rbm[m]
            fz, lr = pool._pick_day(seed[d], p, None), pool._pick_day(seed[d], p, mem)
            use_lr = on[m] and not killed
            out[d] = lr if use_lr else fz
            gap += pool._avg(lr) - pool._avg(fz)
            if gap < -pool.CATASTROPHE:
                killed = True
        mem.learn(seed[d])
    return out


def run(picks: dict[str, list[dict]], sigma: dict, obey_kill: bool, realloc: bool) -> dict:
    nifty = json.loads((PRICES / "_NSEI.json").read_text())
    sessions = sorted(nifty)
    eq, peak, max_dd = START_CAPITAL, START_CAPITAL, 0.0
    paper_wins: list[bool] = []
    days, months = [], {}
    stats = {"trades": 0, "wins": 0, "stopped": 0, "skipped_price": 0, "charges_rs": 0.0, "kill_days": 0,
             "days_traded": 0}
    for d in sorted(picks):
        sel = picks[d]
        if not sel or d not in nifty:
            days.append((d, 0.0))
            continue
        prev = sessions[sessions.index(d) - 1]
        rows = []
        for c in sel:
            px = prices(c["t"])
            if d not in px or prev not in px:
                continue
            rows.append((c, px[prev][3], px[d]))
        kill = len(paper_wins) >= 20 and sum(paper_wins[-20:]) < 9
        trade_real = not (kill and obey_kill)
        if kill:
            stats["kill_days"] += 1
        n = len(rows)
        alloc = eq * LEV * USE / n if n else 0
        if realloc:
            ok = [r for r in rows if r[1] <= alloc]
            alloc = eq * LEV * USE / len(ok) if ok else 0
        pnl_day = 0.0
        for c, prev_close, (o, h, lo, cl) in rows:
            qty = int(alloc // prev_close)
            sp = max(2.5 * sigma.get((d, c["t"]), 0.02), 0.01)
            stop = o * (1 + sp)
            if h >= stop:
                exit_px, stopped = stop * (1 + STOP_SLIP), True
            else:
                exit_px, stopped = cl + EXIT_1515 * o, False
            paper_wins.append((o - exit_px) / o > 0.00106)  # the ledger's paper result: after 0.106% charges
            if qty < 1:
                stats["skipped_price"] += 1
                continue
            if not trade_real:
                continue
            chg = playbook.charges(qty * o)
            pnl = qty * (o - exit_px) - chg
            pnl_day += pnl
            stats["trades"] += 1
            stats["wins"] += pnl > 0
            stats["stopped"] += stopped
            stats["charges_rs"] += chg
        if pnl_day:
            stats["days_traded"] += 1
        eq += pnl_day
        peak = max(peak, eq)
        max_dd = max(max_dd, 1 - eq / peak)
        days.append((d, pnl_day))
        months[d[:7]] = months.get(d[:7], 0.0) + pnl_day
    traded = [p for _, p in days if p]
    streak = worst_streak = 0
    for _, p in days:
        if p < 0:
            streak += 1
            worst_streak = max(worst_streak, streak)
        elif p > 0:
            streak = 0
    first, last = sorted(picks)[0], sorted(picks)[-1]
    n0 = nifty[first][0]
    return {
        "start": first, "end": last, "start_rs": START_CAPITAL, "end_rs": round(eq), "return_pct": round((eq / START_CAPITAL - 1) * 100, 1),
        "nifty_same_period_pct": round((nifty[last][3] / n0 - 1) * 100, 1),
        "max_drawdown_pct": round(max_dd * 100, 1),
        "best_day_rs": round(max(traded, default=0)), "worst_day_rs": round(min(traded, default=0)),
        "losing_days_in_a_row_max": worst_streak,
        **{k: (round(v) if isinstance(v, float) else v) for k, v in stats.items()},
        "win_rate": round(stats["wins"] / stats["trades"], 3) if stats["trades"] else None,
        "months_rs": {m: round(v) for m, v in months.items()},
    }


def main() -> None:
    seed = pool.seed()["days"]
    sigma = {(r["day"], r["ticker"]): float(r["sigma_d"]) for r in csv.DictReader(open(ROOT / "reports" / "bt_rows.csv"))
             if r["variant"] == "jevsoft" and r["sigma_d"] not in ("", None)}
    picks = picks_by_day(seed)
    out = {"as_live_obeying_kill_switch": run(picks, sigma, True, False),
           "as_live_ignoring_kill_switch": run(picks, sigma, False, False),
           "fix_realloc_skipped_slices": run(picks, sigma, True, True),
           # unseen by every design choice (rules.json was trained up to 2026-08-07)
           "clean_unseen_window": run({d: v for d, v in picks.items() if d >= "2026-08-07"}, sigma, True, False)}
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
