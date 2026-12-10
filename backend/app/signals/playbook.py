"""
The trading playbook: which stocks to trade (and which to just watch) for the current or next
session, using only the rules that held up in the year-long backtest.

Market open    -> today's tradable calls, checked against the opening gap and the move so far.
Market closed  -> plan for the next session: the stocks the overnight news is most likely to
                  move at the open, each with entry conditions to check at 09:15, a stop and a
                  target for its horizon, and the backtested record of that kind of call.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.signals import jev, market, montecarlo, rules
from app.signals.universe import STOCK_BY_TICKER, intraday_block

IST = timezone(timedelta(hours=5, minutes=30))
_jev_trade_cache: dict[str, float | None] = {}
_cache: dict[tuple, tuple[float, dict]] = {}


def next_session(now: datetime | None = None) -> str:
    t = (now or datetime.now(timezone.utc)).astimezone(IST)
    d = t.date()
    if t.weekday() >= 5 or (t.hour, t.minute) > (15, 30):
        d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.strftime("%a %d %b %Y")


async def _jev_trade(key: str, row: dict, headlines: list[str]) -> float | None:
    if key in _jev_trade_cache:
        return _jev_trade_cache[key]
    if not jev.enabled():
        return None
    url, api_key, model = jev._endpoint()
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(url, headers={"Authorization": f"Bearer {api_key}"},
                             json={"model": model, "state": jev.trade_state(row, headlines),
                                   "questions": jev.trade_questions(row["side"], row["horizon"])})
            r.raise_for_status()
            p = jev.parse(r.json()).get("works")
    except Exception:  # noqa: BLE001
        p = None
    _jev_trade_cache[key] = p
    return p


async def build(snap: dict, limit: int = 30) -> dict:
    mkt = snap.get("market") or {}
    is_open = bool(mkt.get("open"))
    key = (snap.get("generated_at"), limit)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    ctx = {}
    try:
        ctx = await market.context()
    except Exception:  # noqa: BLE001
        pass
    board = [b for b in snap.get("board", []) if b.get("ticker") in STOCK_BY_TICKER and abs(b.get("net") or 0) >= 0.15]
    board = board[:limit]
    ev_titles = {e["id"]: [i["title"] for i in e.get("items", [])[:2]] for e in snap.get("events", [])}
    ev_vel = {e["id"]: e.get("velocity") for e in snap.get("events", [])}
    seed_key = str(snap.get("generated_at"))[:13]

    async def one(b: dict) -> list[dict]:
        out = []
        for h in (1, 5):
            res = await montecarlo.run(b["ticker"], b, h, 3000, seed_key)
            if not res:
                continue
            sigma_d = res["daily_vol_pct"] / 100
            s = 1 if b["net"] > 0 else -1
            f = {"net": b["net"], "stale": b.get("stale"), "sigma_d": sigma_d,
                 "velocity": ev_vel.get(b["events"][0]["event_id"]) if b.get("events") else None,
                 "vix_pct": ctx.get("vix_pct"), "nifty_tr5": ctx.get("nifty_tr5")}
            if b.get("reaction_pct") is not None and sigma_d:
                f["pre_sig"] = round(s * b["reaction_pct"] / 100 / sigma_d, 2)
            if is_open and b.get("day_open") and b.get("prev_close") and sigma_d:
                f["gap_sig"] = round(s * math.log(b["day_open"] / b["prev_close"]) / sigma_d, 2)
            heads = [t for e in b["events"][:3] for t in ev_titles.get(e["event_id"], [])]
            chk = rules.check(res["action"], h, f)
            jt_rule = (chk.get("rule") or {}).get("jev_trade")
            if res["action"] != "HOLD" and jt_rule is not None:  # only when the tested rules use it (saves Jev credit)
                side = 1 if "BUY" in res["action"] else -1
                st = STOCK_BY_TICKER[b["ticker"]]
                trow = {"name": st.name, "ticker": st.ticker, "sector": st.sector, "side": side, "horizon": h,
                        "net": b["net"], "driver": b["events"][0]["label"].split(":")[0],
                        "pre_pct": b.get("reaction_pct") or 0.0, "pre_sig": f.get("pre_sig") or 0.0,
                        "gap_pct": (math.log(b["day_open"] / b["prev_close"]) * 100) if f.get("gap_sig") is not None else 0.0,
                        "vix_pct": ctx.get("vix_pct") or 0.5}
                jkey = f"{datetime.now(IST).date()}|{st.ticker}|{h}|{side}"
                f["jev_p"] = await _jev_trade(jkey, trow, heads)
                chk = rules.check(res["action"], h, f)
            why_not = intraday_block(b["ticker"], res.get("price"))
            if why_not and h <= 2:
                chk["tradable"] = False
                chk["blocked_by"] = chk["blocked_by"] + [why_not]
            if (b.get("satellite_share") or 0) > 0.5:
                chk["tradable"] = False
                chk["blocked_by"] = chk["blocked_by"] + ["driven by satellite / commodity-outlook data, not yet backtested at stock level"]
            out.append({
                "ticker": b["ticker"], "name": res["name"], "sector": res["sector"], "horizon_days": h,
                "action": res["action"], "p_up": res["p_up"], "edge_sigma": res["edge_sigma"],
                "price": res["price"], "plan": res["plan"], "range_pct": res["range_pct"],
                "signal": {"net": b["net"], "bias": b.get("bias"), "conflicted": b.get("conflicted"),
                           "reaction_pct": b.get("reaction_pct"), "stale": b.get("stale"),
                           "satellite_share": b.get("satellite_share")},
                "drivers": [e["label"] for e in b["events"][:3]], "headlines": heads[:4],
                "features": f, "jev_p": f.get("jev_p"),
                "tradable": chk["tradable"], "blocked_by": chk["blocked_by"], "grade": chk.get("grade", "none"),
                "open_condition": chk["open_condition"] if not is_open else None,
                "record": chk.get("record"), "why": res["why"],
            })
        return out

    rows = [r for rs in await asyncio.gather(*[one(b) for b in board], return_exceptions=True)
            if isinstance(rs, list) for r in rs]
    _apply_rank(rows)
    trades = [r for r in rows if r["tradable"]]
    trades.sort(key=lambda r: ((r.get("rank") or {}).get("position", 99), -abs(r["edge_sigma"])))
    # watch list: most affected stocks (strongest news exposure), one row per stock
    seen, watch = set(), []
    for b in board:
        if b["ticker"] in seen:
            continue
        seen.add(b["ticker"])
        r5 = next((r for r in rows if r["ticker"] == b["ticker"] and r["horizon_days"] == 5), None)
        r1 = next((r for r in rows if r["ticker"] == b["ticker"] and r["horizon_days"] == 1), None)
        watch.append({"ticker": b["ticker"], "name": b.get("name"), "sector": b.get("sector"), "net": b["net"],
                      "bias": b.get("bias"), "price": b.get("price"), "change_pct": b.get("change_pct"),
                      "drivers": [e["label"] for e in b["events"][:2]],
                      "expected_move_1d_pct": round((r1 or {}).get("range_pct", {}).get("p75", 0) -
                                                    (r1 or {}).get("range_pct", {}).get("p25", 0), 2) if r1 else None,
                      "call_1d": (r1 or {}).get("action"), "call_5d": (r5 or {}).get("action"),
                      "tradable": any(r["tradable"] for r in rows if r["ticker"] == b["ticker"]),
                      "blocked_by": sorted({x for r in rows if r["ticker"] == b["ticker"] for x in r["blocked_by"]})})
    out = {
        "generated_at": snap.get("generated_at"), "market": mkt, "mode": "live" if is_open else "next_session",
        "session": "today" if is_open else next_session(), "context": ctx,
        "rules_period": rules.config().get("period"), "rules_note": rules.config().get("note"),
        "trades": trades, "watch": watch[:25], "all_calls": rows,
        "grade": max((t.get("grade", "none") for t in trades), key=["none", "paper", "proven"].index, default="none"),
        "grade_note": {"proven": "Edge proven on unseen data after costs.",
                       "paper": "PAPER TRADE ONLY: positive on unseen data but not statistically proven after "
                                "realistic costs for a small account. The forward-test ledger records these; "
                                "risk real money only once its live record holds up.",
                       "none": "No call type is tradable today."},
    }
    _cache.clear()
    _cache[key] = (time.time(), out)
    return out


def _apply_rank(rows: list[dict]) -> None:
    """Rules may cap a call type to the top-k calls of the day by a lead-event feature
    (backtest: SELL 1D, top 3 by news velocity). Calls below the cut become watch-only."""
    by_type: dict[str, list[dict]] = {}
    for r in rows:
        ct = rules.call_type(r["action"], r["horizon_days"])
        if r["tradable"] and ct:
            by_type.setdefault(ct, []).append(r)
    for ct, lst in by_type.items():
        rk = ((rules.config().get("calls") or {}).get(ct) or {}).get("rank")
        if not rk:
            continue
        feat, k = rk["by"], int(rk.get("top", 3))
        lst.sort(key=lambda r: -((r["features"].get(feat) if feat != "edge" else abs(r["edge_sigma"])) or 0))
        for i, r in enumerate(lst):
            r["rank"] = {"by": feat, "position": i + 1, "of": len(lst), "top": k,
                         "value": r["features"].get(feat)}
            if i >= k:
                r["tradable"] = False
                r["blocked_by"] = r["blocked_by"] + [f"ranked #{i + 1} by news {feat} (only the top {k} a day held up in testing)"]


def seed(s: str) -> int:
    return int(hashlib.sha1(s.encode()).hexdigest()[:8], 16)
