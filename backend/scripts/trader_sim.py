"""Act as a small retail trader who follows the FIOS playbook every day, using the year of replayed
signals (reports/bt_rows.csv, built by bt_collect/bt_run from GDELT history) and real daily prices.

Realistic for a ₹10-20k account at a discount broker:
  * intraday (MIS) shorts entered at the 09:15 open, squared off at the close
  * leverage 5x (MIS) or 1x, whole shares only (a ₹12,000 stock can't be bought with ₹5,000)
  * full Indian intraday charges (brokerage min(₹20, 0.03%), STT 0.025% sell side, NSE txn,
    SEBI fee, stamp duty 0.003% buy side, GST 18%) plus slippage at the open and the close
  * optional stop-loss order at the playbook's stop (1 sigma); stop is assumed hit first when the
    day touched both stop and target (conservative)
Reports monthly rupee P&L, split into the in-sample part (rules chosen there) and the unseen part.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from bt_analyze import load  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
_px: dict[str, dict] = {}


def price_on(ticker: str, day: str) -> list[float] | None:
    sym = STOCK_BY_TICKER[ticker].yahoo
    if sym not in _px:
        p = ROOT / "cache/prices" / f"{sym}.json"
        _px[sym] = json.loads(p.read_text()) if p.exists() else {}
    return _px[sym].get(day)


def charges(buy_val: float, sell_val: float, flat: float | None = None) -> float:
    """Indian equity intraday charges for one round trip (discount-broker schedule)."""
    if flat is not None:
        brokerage = 2 * flat
    else:
        brokerage = min(20.0, 0.0003 * buy_val) + min(20.0, 0.0003 * sell_val)
    turnover = buy_val + sell_val
    stt = 0.00025 * sell_val
    txn = 0.0000297 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_val
    gst = 0.18 * (brokerage + txn + sebi)
    return brokerage + stt + txn + sebi + stamp + gst


def pick(rows, side: str, k: int, min_net: float, rank: str = "velocity", calls=None) -> dict[str, list[dict]]:
    calls = calls or (("SELL", "STRONG SELL") if side == "SELL" else ("BUY", "STRONG BUY"))
    byd = defaultdict(list)
    for r in rows:
        if r["r_oc"] is None or r["call_h1"] not in calls or abs(r["net"]) < min_net:
            continue
        byd[r["day"]].append(r)
    key = {"velocity": lambda r: -(r["velocity"] or 0), "net": lambda r: -abs(r["net"])}[rank]
    return {d: sorted(v, key=key)[:k] for d, v in sorted(byd.items())}


def simulate(days: dict[str, list[dict]], capital: float, lev: float, slip: float, stop: bool,
             flat: float | None = None, sign: int = -1, stop_mult: float = 1.0, target: bool = False,
             hedge: bool = False, entry_slip: float | None = None, compound: bool = False) -> list[dict]:
    """One record per trade, in rupees. hedge=True pairs every short with an equal long in a Nifty ETF
    (NIFTYBEES, ~₹280 a unit), which turns the outright short into the 'vs Nifty' trade that was tested;
    it uses half the buying power for the stock leg."""
    out = []
    equity = capital
    for d, lst in days.items():
        base = equity if compound else capital  # compound: size each day from starting capital + P&L so far
        alloc = base * lev / max(len(lst), 1) / (2 if hedge else 1)
        day_start = len(out)
        for r in lst:
            bar = price_on(r["ticker"], d)
            if not bar:
                continue
            o = bar[0]
            qty = math.floor(alloc / o)
            if qty < 1:
                out.append({"day": d, "ticker": r["ticker"], "skipped": "price above allocation"})
                continue
            ret = r["r_oc"]  # close/open - 1
            exit_how = "close"
            sd = r["sigma_d"] or 0.02
            stp, tgt = max(stop_mult * sd, 0.007), max(1.5 * sd, 0.01)
            adverse = (r["hi_oc"] if sign < 0 else -r["lo_oc"]) if r["hi_oc"] is not None else None
            favour = (-r["lo_oc"] if sign < 0 else r["hi_oc"]) if r["lo_oc"] is not None else None
            if stop and adverse is not None and adverse >= stp:
                ret, exit_how = -sign * stp, "stop"
            elif target and favour is not None and favour >= tgt:
                ret, exit_how = sign * tgt, "target"
            exit_px = o * (1 + ret)
            # slippage: worse fill on both legs
            es = slip if entry_slip is None else entry_slip  # 0 when the order goes into the 09:00-09:08 pre-open auction
            entry_fill = o * (1 - es) if sign < 0 else o * (1 + es)  # short sells lower, long buys higher
            exit_fill = exit_px * (1 + slip) if sign < 0 else exit_px * (1 - slip)
            if exit_how == "stop":
                exit_fill = exit_px * (1 + 2 * slip) if sign < 0 else exit_px * (1 - 2 * slip)  # stops fill worse
            if sign < 0:
                sell_val, buy_val = qty * entry_fill, qty * exit_fill
            else:
                buy_val, sell_val = qty * entry_fill, qty * exit_fill
            gross = sell_val - buy_val
            ch = charges(buy_val, sell_val, flat)
            if hedge and r.get("x_oc") is not None:
                n_oc = r["r_oc"] - r["x_oc"]  # Nifty open->close that day
                etf = 280.0
                q2 = math.floor(qty * o / etf)
                b2, s2 = q2 * etf * (1 + 0.0002), q2 * etf * (1 + n_oc) * (1 - 0.0002)
                gross += (s2 - b2) * (1 if sign < 0 else -1)  # long ETF against a short, short ETF against a long
                ch += charges(b2, s2, flat)
            out.append({"day": d, "ticker": r["ticker"], "qty": qty, "entry": round(o, 2), "exit": exit_how,
                        "gross": gross, "charges": ch, "pnl": gross - ch, "exposure": qty * o})
        equity += sum(t.get("pnl", 0) for t in out[day_start:])
    return out


def summarize(trades: list[dict], capital: float, cut: str) -> dict:
    done = [t for t in trades if "pnl" in t]
    byd, bym = defaultdict(float), defaultdict(lambda: {"pnl": 0.0, "trades": 0, "wins": 0, "charges": 0.0})
    for t in done:
        byd[t["day"]] += t["pnl"]
        m = bym[t["day"][:7]]
        m["pnl"] += t["pnl"]; m["trades"] += 1; m["wins"] += t["pnl"] > 0; m["charges"] += t["charges"]
    eq, peak, mdd = 0.0, 0.0, 0.0
    for d in sorted(byd):
        eq += byd[d]; peak = max(peak, eq); mdd = max(mdd, peak - eq)

    def part(f):
        ts = [t for t in done if f(t["day"])]
        ds = [v for d, v in byd.items() if f(d)]
        if not ts:
            return {}
        months = sorted({t["day"][:7] for t in ts})
        return {"trades": len(ts), "days": len(ds), "win_rate": round(sum(t["pnl"] > 0 for t in ts) / len(ts), 3),
                "net_rs": round(sum(t["pnl"] for t in ts)), "charges_rs": round(sum(t["charges"] for t in ts)),
                "avg_trade_rs": round(sum(t["pnl"] for t in ts) / len(ts), 1),
                "per_month_rs": round(sum(t["pnl"] for t in ts) / len(months)),
                "return_on_capital_pct": round(100 * sum(t["pnl"] for t in ts) / capital, 1),
                "worst_day_rs": round(min(ds)), "best_day_rs": round(max(ds)),
                "months_positive": f"{sum(bym[m]['pnl'] > 0 for m in months)}/{len(months)}",
                "stops_hit": sum(t["exit"] == "stop" for t in ts)}
    return {"in_sample": part(lambda d: d < cut), "unseen": part(lambda d: d >= cut), "all": part(lambda d: True),
            "max_drawdown_rs": round(mdd),
            "skipped": sum(1 for t in trades if "skipped" in t),
            "monthly": {m: {"pnl": round(v["pnl"]), "trades": v["trades"], "wins": v["wins"],
                            "charges": round(v["charges"]), "unseen": m >= cut[:7]} for m, v in sorted(bym.items())}}


def grid(rows, cut) -> None:
    days = pick(rows, "SELL", 3, 0.3)
    print(f"{'capital':>7} {'lev':>3} {'slip%':>5} {'stop':>4} {'hedge':>5} | {'unseen ₹/mo':>11} {'all ₹/mo':>8} "
          f"{'win%':>5} {'maxDD ₹':>8} {'worst mo ₹':>10} {'mo+':>5}")
    for cap in (10000, 15000, 20000):
        for lev in (1, 2, 3, 5):
            for slip in (0.0005, 0.001):
                for stop in (False, True):
                    for hedge in (False, True):
                        r = summarize(simulate(days, cap, lev, slip, stop, hedge=hedge), cap, cut)
                        worst = min(v["pnl"] for v in r["monthly"].values())
                        print(f"{cap:>7} {lev:>3} {slip*100:>5.2f} {str(stop)[0]:>4} {str(hedge)[0]:>5} | "
                              f"{r['unseen']['per_month_rs']:>11} {r['all']['per_month_rs']:>8} "
                              f"{r['all']['win_rate']*100:>5.1f} {r['max_drawdown_rs']:>8} {worst:>10} "
                              f"{r['all']['months_positive']:>5}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=15000)
    ap.add_argument("--lev", type=float, default=5)
    ap.add_argument("--slip", type=float, default=0.0005)
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--variant", default="jevsoft")
    ap.add_argument("--out", default="")
    ap.add_argument("--hedge", action="store_true")
    ap.add_argument("--grid", action="store_true")
    ap.add_argument("--auction", action="store_true", help="enter in the pre-open auction (no entry slippage)")
    a = ap.parse_args()
    rows = [r for r in load(ROOT / "reports/bt_rows.csv") if r["variant"] == a.variant]
    for r in rows:
        r["velocity"] = float(r["velocity"]) if r.get("velocity") not in (None, "") else None
    cut = json.loads((ROOT / "app/signals/data/rules.json").read_text())["calls"]["SELL 1D"]["rank"]["daily"]["test_from"]
    if a.grid:
        return grid(rows, cut)
    days = pick(rows, "SELL", 3, 0.3)
    res = summarize(simulate(days, a.capital, a.lev, a.slip, a.stop, hedge=a.hedge,
                             entry_slip=0.0 if a.auction else None), a.capital, cut)
    print(json.dumps({k: v for k, v in res.items() if k != "monthly"}, indent=1))
    for m, v in res["monthly"].items():
        print(m, ("UNSEEN " if v["unseen"] else "in-smp "), f"{v['pnl']:>7}", v["trades"], v["wins"], v["charges"])
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
