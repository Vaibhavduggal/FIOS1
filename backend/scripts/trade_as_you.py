"""Trade as the user would have: ₹15,000 account, following FIOS's playbook every morning, Mar-Dec 2026.

Every trading day, in order, with nothing from the future:
  08:45  FIOS's list. The day's news calls (replayed from GDELT history, reports/bt_rows.csv) go through
         the PRODUCTION code: rules.check (signal floor, India VIX percentile), playbook._apply_rank
         (top 5 by news velocity) and playbook.capital_plan (3x MIS buying power from the CURRENT equity,
         whole shares at yesterday's close, 2.5-sigma SL-M stop). The rule in force each month is the one
         the walk-forward picked from earlier months only (reports/bt_walkforward.json), so this is the
         rule a trader would actually have had at the time.
  09:07  Pre-open check: if Nifty is indicated more than +0.3% above yesterday's close, no shorts.
  09:08  Short the quantities in the pre-open auction (fill = official open, minus entry slippage).
  day    SL-M stop at the planned price: if the day's high reaches it, out at the stop plus 2x slippage.
  15:15  Otherwise square off at the close plus exit slippage.
  costs  Full Zerodha-style intraday charges per order (brokerage min ₹20/0.03%, STT, NSE, SEBI, stamp, GST).
  money  Profits and losses stay in the account; tomorrow's size comes from tonight's equity.
         Money-plan kill switch: stop if the account falls ₹3,000 below the start.

Writes reports/trade_as_you.json (summary, months, every day) and reports/trade_as_you.md (the diary).
"""
from __future__ import annotations

import copy
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bt_analyze import load  # noqa: E402
from trader_sim import charges, price_on  # noqa: E402
from app.signals import playbook, rules  # noqa: E402
from app.signals.universe import MIN_PRICE, NOT_INTRADAY, STOCK_BY_TICKER  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
START, END = "2026-03-01", "2026-12-31"
KILL = 3000.0


def setup():
    rows = load(ROOT / "reports/bt_rows.csv")
    nx = json.loads((ROOT / "cache/prices/_NSEI.json").read_text())
    nd = sorted(nx)
    prev = {nd[i]: nd[i - 1] for i in range(1, len(nd))}
    by = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r["call_h1"] in ("SELL", "STRONG SELL"):
            by[r["variant"]][r["day"]].append(r)
    picks = {p["month"]: p["rule"] for p in json.loads((ROOT / "reports/bt_walkforward.json").read_text())["picks"]}
    days = sorted(d for d in {r["day"] for r in rows} if START <= d <= END)
    return by, nx, prev, picks, days


def _f(v):
    return float(v) if v not in (None, "") else None


def use_rule(base_cfg: dict, wf: dict | None, k_cap: int, filters: bool) -> dict:
    cfg = copy.deepcopy(base_cfg)
    c = cfg["calls"]["SELL 1D"]
    if wf:
        c["rule"].update(min_net=wf["min_net"], vix=wf["vix"] if filters else None,
                         ngap=wf["ngap"] if filters else None,
                         trend=(wf.get("trend") is not None) if filters else False)
        c["rank"]["top"] = min(wf["k"], k_cap)
    c["tradable"] = True
    return cfg


def run(variant="jevsoft", capital=15000.0, entry_slip=0.0002, exit_slip=0.0003, k_cap=5, filters=True,
        diary=False):
    by, nx, prev, picks, days = setup()
    base_cfg = json.loads((ROOT / "app/signals/data/rules.json").read_text())
    equity, peak, max_dd, killed = capital, capital, 0.0, None
    log, trades = [], []
    for d in days:
        if killed:
            break
        wf = picks.get(d[:7])
        rules._cache = use_rule(base_cfg, wf, k_cap, filters)
        pd = prev.get(d)
        ngap = nx[d][0] / nx[pd][3] - 1 if pd and d in nx else None
        # 08:45: build FIOS's list exactly as the playbook does
        cands = []
        for r in by[variant].get(d, []):
            t = r["ticker"]
            if t not in STOCK_BY_TICKER or t in NOT_INTRADAY or r["r_oc"] is None:
                continue
            pbar = price_on(t, pd) if pd else None
            bar = price_on(t, d)
            if not pbar or not bar:
                continue
            last = pbar[3]
            if last < MIN_PRICE:
                continue
            sd = _f(r["sigma_d"]) or 0.02
            f = {"net": r["net"], "vix_pct": _f(r["vix_pct"]), "nifty_tr5": _f(r["nifty_tr5"]),
                 "velocity": _f(r["velocity"]), "nifty_gap": None}
            chk = rules.check(r["call_h1"], 1, f)
            cands.append({"ticker": t, "action": r["call_h1"], "horizon_days": 1, "price": last,
                          "edge_sigma": r["net"], "features": f, "tradable": chk["tradable"],
                          "blocked_by": chk["blocked_by"], "plan": {"stop_pct": round(max(2.5 * sd, 0.01) * 100, 2)},
                          "_bar": bar})
        playbook._apply_rank(cands)
        lst = [c for c in cands if c["tradable"]]
        lst.sort(key=lambda c: c["rank"]["position"] if c.get("rank") else 99)
        day = {"day": d, "equity_start": round(equity), "calls": len(cands), "list": [c["ticker"] for c in lst],
               "nifty_gap_pct": round(ngap * 100, 2) if ngap is not None else None}
        if not lst:
            blocks = {b.split(" (")[0] for c in cands for b in c["blocked_by"]}
            day["action"] = "no trade: " + ("; ".join(sorted(blocks))[:120] if blocks else "no SELL call")
            log.append(day)
            continue
        # 09:07: pre-open Nifty check
        lim = rules._cache["calls"]["SELL 1D"]["rule"].get("ngap")
        if lim is not None and ngap is not None and ngap > lim:
            day["action"] = f"no trade: Nifty pre-open {ngap * 100:+.2f}% (> +{lim * 100:.1f}%)"
            log.append(day)
            continue
        plan = playbook.capital_plan(lst, equity)
        pnl_day, done = 0.0, []
        for c in lst:
            o = c["order"]
            if o.get("skip"):
                done.append({"ticker": c["ticker"], "skip": o["skip"]})
                continue
            op, hi, lo, cl = c["_bar"]
            qty, stop_px = o["qty"], o["stop_price"]
            entry = op * (1 - entry_slip)
            if hi >= stop_px and stop_px > op:
                exit_px, how = stop_px * (1 + 2 * exit_slip), "stop"
            elif stop_px <= op:  # opened above the stop: SL-M triggers at once
                exit_px, how = op * (1 + 2 * exit_slip), "stop at open"
            else:
                exit_px, how = cl * (1 + exit_slip), "15:15"
            sell_v, buy_v = qty * entry, qty * exit_px
            ch = charges(buy_v, sell_v)
            pnl = sell_v - buy_v - ch
            pnl_day += pnl
            rec = {"day": d, "ticker": c["ticker"], "qty": qty, "entry": round(entry, 2), "exit": round(exit_px, 2),
                   "how": how, "charges": round(ch, 1), "pnl": round(pnl, 1), "value": round(qty * op)}
            trades.append(rec)
            done.append(rec)
        equity += pnl_day
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        day.update(action="traded", orders=done, pnl=round(pnl_day, 1), equity_end=round(equity),
                   buying_power=round(plan["buying_power"]))
        log.append(day)
        if equity <= capital - KILL:
            killed = d
    months = defaultdict(lambda: {"pnl": 0.0, "trades": 0, "days_traded": 0, "wins": 0})
    for t in trades:
        m = months[t["day"][:7]]
        m["pnl"] += t["pnl"]
        m["trades"] += 1
        m["wins"] += t["pnl"] > 0
    for day in log:
        months[day["day"][:7]]["days_traded"] += day.get("action") == "traded"
        months[day["day"][:7]].setdefault("equity_end", day.get("equity_end") or day["equity_start"])
        months[day["day"][:7]]["equity_end"] = day.get("equity_end") or day["equity_start"]
    for m in months.values():
        m["pnl"] = round(m["pnl"])
    n = len(trades)
    summary = {"variant": variant, "start": capital, "end": round(equity), "net": round(equity - capital),
               "return_pct": round((equity / capital - 1) * 100, 1), "trades": n,
               "win_rate": round(sum(t["pnl"] > 0 for t in trades) / n, 3) if n else None,
               "charges": round(sum(t["charges"] for t in trades)), "stops": sum(t["how"] != "15:15" for t in trades),
               "days": len(log), "days_traded": sum(d.get("action") == "traded" for d in log),
               "max_drawdown": round(max_dd), "losing_months": sum(m["pnl"] < 0 for m in months.values()),
               "worst_day": round(min((d.get("pnl", 0) for d in log), default=0)),
               "best_day": round(max((d.get("pnl", 0) for d in log), default=0)), "killed": killed,
               "entry_slip": entry_slip, "exit_slip": exit_slip, "filters": filters}
    return {"summary": summary, "months": dict(sorted(months.items())), "days": log if diary else None}


def write_diary(res: dict, path: Path) -> None:
    s = res["summary"]
    lines = [f"# Trading FIOS as you: ₹{s['start']:,.0f} → ₹{s['end']:,.0f} ({s['return_pct']:+.1f}%), Mar-Dec 2026", "",
             "| Month | Days traded | Trades | Wins | P&L | Account at month end |", "|---|---|---|---|---|---|"]
    for m, v in res["months"].items():
        lines.append(f"| {m} | {v['days_traded']} | {v['trades']} | {v['wins']} | ₹{v['pnl']:+,} | ₹{v['equity_end']:,} |")
    lines += ["", "## Every day", ""]
    for d in res["days"]:
        head = f"**{d['day']}** · account ₹{d['equity_start']:,}"
        if d["action"] != "traded":
            lines.append(f"- {head} · {d['action']}")
            continue
        legs = []
        for o in d["orders"]:
            if o.get("skip"):
                legs.append(f"{o['ticker']} skipped")
            else:
                legs.append(f"short {o['ticker']} ×{o['qty']} @ {o['entry']} → {o['exit']} ({o['how']}) ₹{o['pnl']:+,.0f}")
        lines.append(f"- {head} · Nifty pre-open {d['nifty_gap_pct']:+.2f}% · " + "; ".join(legs) +
                     f" · **day ₹{d['pnl']:+,.0f} → ₹{d['equity_end']:,}**")
    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    main_run = run(diary=True)
    out = {"main": main_run["summary"], "months": main_run["months"], "checks": {}}
    out["checks"]["double_slippage"] = run(entry_slip=0.0005, exit_slip=0.0006)["summary"]
    out["checks"]["no_jev_weighting"] = run(variant="base")["summary"]
    out["checks"]["no_market_filters"] = run(filters=False)["summary"]
    out["checks"]["top3_only"] = run(k_cap=3)["summary"]
    (ROOT / "reports/trade_as_you.json").write_text(json.dumps({**out, "days": main_run["days"]}, indent=1))
    write_diary(main_run, ROOT / "reports/trade_as_you.md")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
