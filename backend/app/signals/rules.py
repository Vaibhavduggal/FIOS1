"""
Trade rules chosen by the year-long walk-forward backtest (scripts/bt_analyze.py).

The Monte Carlo layer proposes BUY/SELL; these rules decide whether the call is tradable,
using only information available before the trade, exactly as tested:

  min_net    signal strength floor
  confirm k  skip if the stock already moved against the signal by > k daily sigmas since
             the news broke (the market disagrees)
  gap k      skip if the opening gap is > k sigmas against the signal (checked at 09:15;
             before the open it becomes a condition on the plan)
  stale x    skip if more than x of the signal comes from stories already live a day earlier
  vix p      skip when India VIX is above its p-th percentile of the past year
  ngap g     shorts: skip when Nifty opens more than g above yesterday's close (longs: below -g)
  trend      BUY only in a rising Nifty (5-day), SELL only in a falling one
  jev_trade  skip if Jev's probability that the trade works is below this

Config lives in data/rules.json, one entry per call type ("BUY 1D", "SELL 5D", ...);
call types with "tradable": false are shown as watch-only.
"""

from __future__ import annotations

import json
from pathlib import Path

_PATH = Path(__file__).with_name("data") / "rules.json"
_cache: dict | None = None


_learned: dict | None = None


def config() -> dict:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(_PATH.read_text())
        except Exception:  # noqa: BLE001
            _cache = {}
        if _learned:
            _overlay(_cache, _learned)
    return _cache


def _overlay(cfg: dict, lr: dict) -> None:
    c = (cfg.get("calls") or {}).get("SELL 1D")
    if not c:
        return
    c["rule"] = {**c.get("rule", {}), "min_net": lr["min_net"], "vix": lr["vix"], "ngap": lr["ngap"],
                 "tr5_max": lr["tr5_max"]}
    c["rank"] = {**(c.get("rank") or {"by": "velocity"}), "top": lr["top"]}
    c["learned"] = lr


def set_learned(lr: dict | None) -> None:
    """Use this month's re-picked SELL 1D rule (app.signals.pool) in place of the shipped one."""
    global _learned, _cache
    if lr != _learned:
        _learned, _cache = lr, None


def call_type(action: str, horizon: int) -> str | None:
    if action == "HOLD":
        return None
    side = "SELL" if "SELL" in action else "BUY"
    return f"{side} {'1D' if horizon <= 2 else '5D'}"


def check(action: str, horizon: int, f: dict) -> dict:
    """Apply the rules for this call type to features f.

    f keys (any may be missing): net, pre_sig, gap_sig, stale, vix_pct, nifty_tr5, jev_p, jev_ok, jev_why.
    Returns {"tradable": bool, "blocked_by": [...], "open_condition": {...} | None, "rule": {...}}.
    """
    ct = call_type(action, horizon)
    rule = (config().get("calls") or {}).get(ct or "")
    if not ct:
        return {"tradable": False, "blocked_by": ["simulation sees no edge after volatility (HOLD)"],
                "open_condition": None, "rule": None}
    if not rule:
        return {"tradable": False, "blocked_by": ["no tested rule for this call type"], "open_condition": None,
                "rule": None}
    side = 1 if ct.startswith("BUY") else -1
    r = rule.get("rule", {})
    blocked = []
    if not rule.get("tradable"):
        blocked.append("this call type had no edge in the backtest")
    net = abs(f.get("net") or 0)
    if net < r.get("min_net", 0.3):
        blocked.append(f"signal {net:.2f} below the {r.get('min_net', 0.3)} floor")
    if r.get("confirm") is not None and f.get("pre_sig") is not None and f["pre_sig"] < -r["confirm"]:
        blocked.append(f"price already moved {abs(f['pre_sig']):.1f} sigma against the signal (market disagrees)")
    if r.get("gap") is not None and f.get("gap_sig") is not None and f["gap_sig"] < -r["gap"]:
        blocked.append(f"opened {abs(f['gap_sig']):.1f} sigma against the signal")
    if r.get("stale") is not None and f.get("stale") is not None and f["stale"] > r["stale"]:
        blocked.append(f"{f['stale']:.0%} of the signal is old news (already live yesterday)")
    if r.get("vix") is not None and f.get("vix_pct") is None:
        blocked.append("India VIX reading unavailable (no trade without the fear check)")
    if r.get("vix") is not None and f.get("vix_pct") is not None and f["vix_pct"] > r["vix"]:
        blocked.append(f"India VIX high ({f['vix_pct']:.0%} percentile)")
    if r.get("ngap") is not None and f.get("nifty_gap") is not None and side * f["nifty_gap"] < -r["ngap"]:
        blocked.append(f"Nifty opened {f['nifty_gap'] * 100:+.2f}% (shorts lost on gap-up days; limit "
                       f"{r['ngap'] * 100:+.1f}%)" if side < 0 else f"Nifty opened {f['nifty_gap'] * 100:+.2f}% against the trade")
    if (r.get("tr5_max") is not None or r.get("trend")) and f.get("nifty_tr5") is None:
        blocked.append("Nifty trend unavailable (no trade without the trend check)")
    if r.get("tr5_max") is not None and f.get("nifty_tr5") is not None and f["nifty_tr5"] > r["tr5_max"]:
        blocked.append(f"Nifty up {f['nifty_tr5'] * 100:+.1f}% over 5 days (this month's rule skips above "
                       f"{r['tr5_max'] * 100:+.1f}%)")
    if r.get("trend") and f.get("nifty_tr5") is not None and (f["nifty_tr5"] > 0) != (side > 0):
        blocked.append("against the Nifty's 5-day trend")
    if f.get("jev_ok") is False:
        blocked.append(f.get("jev_why") or "Jev unavailable (no trade without Jev's headline check)")
    if r.get("jev_trade") is not None:
        p = f.get("jev_p")
        if p is None or p < r["jev_trade"]:
            blocked.append(f"Jev gives this trade {p:.0%}" if p is not None else "no Jev check available")
    cond = None
    if r.get("ngap") is not None and f.get("nifty_gap") is None:
        lim = r["ngap"] * 100
        cond = {"nifty_max_gap_pct": lim,
                "text": f"Skip ALL shorts if Nifty's pre-open price (09:07) is more than {lim:.1f}% above "
                        f"yesterday's close" if side < 0 else f"Skip if Nifty opens more than {lim:.1f}% below yesterday's close"}
    if r.get("gap") is not None and f.get("gap_sig") is None and f.get("sigma_d"):
        # before the open: the gap rule becomes a price condition for 09:15
        lim = r["gap"] * f["sigma_d"] * 100
        cond = {"max_gap_against_pct": round(lim, 2),
                "text": f"Skip if it opens more than {lim:.1f}% {'below' if side > 0 else 'above'} the last close"}
    return {"tradable": not blocked, "blocked_by": blocked, "open_condition": cond, "rule": r,
            "grade": grade(rule), "record": {k: rule.get(k) for k in ("test", "train", "verdict")}}


PROVEN_T = 2.0  # unseen-period day-clustered t needed before a call type is called proven for real money


def grade(rule: dict | None) -> str:
    """'proven' (unseen t >= 2), 'paper' (positive out of sample but not yet significant: paper-trade it
    and let the forward ledger decide) or 'none'."""
    if not rule or not rule.get("tradable"):
        return "none"
    return "proven" if ((rule.get("test") or {}).get("t_day") or 0) >= PROVEN_T else "paper"
