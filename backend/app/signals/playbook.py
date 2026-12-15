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
import logging
import math
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.signals import jev, limitlearn, market, montecarlo, rules, tradingdays
from app.signals.universe import STOCK_BY_TICKER, intraday_block

IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger("fios.playbook")
_jev_trade_cache: dict[str, float | None] = {}
_cache: dict[tuple, tuple[float, dict]] = {}


def next_session(now: datetime | None = None) -> str:
    t = (now or datetime.now(timezone.utc)).astimezone(IST)
    d = tradingdays.next_trading_day(t.date(), include=(t.hour, t.minute) <= (15, 30))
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
    try:  # this month's SELL 1D rule, re-picked on every scored day before the month (app.signals.pool)
        from app.signals import pool
        lr = await asyncio.wait_for(pool.learned(), timeout=25)
        if lr and lr.get("rule"):
            rules.set_learned(pool.as_rule(lr))
    except Exception as e:  # noqa: BLE001
        logger.warning("learned rule unavailable, using the shipped rule: %s", str(e) or type(e).__name__)
    learn = None
    try:  # background learning: sector track records + monthly guard (app.signals.pool.learning_state)
        from app.signals import pool
        learn = await asyncio.wait_for(pool.learning_state(), timeout=20)
    except Exception as e:  # noqa: BLE001
        logger.warning("learning state unavailable, using the plain ranking: %s", str(e) or type(e).__name__)
    board = [b for b in snap.get("board", []) if b.get("ticker") in STOCK_BY_TICKER and abs(b.get("net") or 0) >= 0.15]
    # display is capped at `limit`, but any stock above the rule's signal floor is still evaluated for a
    # trade (the backtest ranked every stock in the universe, not just the top of the board)
    # (the self-learning SELL 1D model weighs every SELL call down to |net| 0.15, as in its training data)
    board = board[:limit] + board[limit:][:80]
    ev_titles = {e["id"]: [i["title"] for i in e.get("items", [])[:2]] for e in snap.get("events", [])}
    ev_vel = {e["id"]: e.get("velocity") for e in snap.get("events", [])}
    ev_full = {e["id"]: e for e in snap.get("events", [])}
    now_utc = datetime.now(timezone.utc)
    seed_key = str(snap.get("generated_at"))[:13]
    jh = snap.get("jev") or {"on": False, "judged": 0, "wanted": 0, "ok": False}  # no Jev info: fail closed
    jev_why = None if jh["ok"] else (
        "Jev is off (no trade without Jev's headline check: the backtest has no edge without it)" if not jh["on"] else
        f"Jev has judged only {jh['judged']} of {jh['wanted']} key headlines (no trade under "
        f"{jev.MIN_COVERAGE:.0%}: the backtest has no edge without Jev)")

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
                 "vix_pct": ctx.get("vix_pct"), "nifty_tr5": ctx.get("nifty_tr5"),
                 "nifty_gap": ctx.get("nifty_gap") if is_open else None, "jev_ok": jh["ok"], "jev_why": jev_why}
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
            hard = [jev_why] if jev_why else []
            if why_not and h <= 2:
                hard.append(why_not)
            if (b.get("satellite_share") or 0) > 0.5:
                sat = "driven by satellite / commodity-outlook data, not yet backtested at stock level"
                chk["tradable"] = False
                chk["blocked_by"] = chk["blocked_by"] + [sat]
                hard.append(sat)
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
                "hard_blocked_by": hard,
                "learn": _learn_raw(b, ev_full.get(b["events"][0]["event_id"]) if b.get("events") else None,
                                    ctx, sigma_d, await _pre_close(b, ev_full, sigma_d, f.get("pre_sig"), is_open),
                                    now_utc) if h == 1 and "SELL" in res["action"] else None,
            })
        return out

    rows = [r for rs in await asyncio.gather(*[one(b) for b in board], return_exceptions=True)
            if isinstance(rs, list) for r in rs]
    _apply_rank(rows, learn["_mem"].tilt if learn and learn.get("learner_on") else None)
    sell_model = None
    try:  # SELL 1D: the self-learning limit-order model (app.signals.limitlearn), retrained monthly
        from app.signals import pool
        sell_model = await asyncio.wait_for(pool.limit_model(), timeout=20)
    except Exception as e:  # noqa: BLE001
        logger.warning("SELL 1D model unavailable, using the shipped model only: %s", str(e) or type(e).__name__)
    if sell_model is None:
        sell_model = limitlearn.model_from([])
    for r in rows:  # the old rule's SELL 1D decision (this month's re-picked rule), kept for the rule book
        if r.get("horizon_days") == 1 and "SELL" in r.get("action", ""):
            r["rule_book"] = {"on": bool(r["tradable"]), "blocked_by": list(r["blocked_by"]),
                              "rank": r.get("rank"), "open_condition": r.get("open_condition")}
    limitlearn.choose(rows, *sell_model)
    _merge_books(rows)
    trades = [r for r in rows if r["tradable"]]
    trades.sort(key=lambda r: ((r.get("rank") or {}).get("position", 99), -abs(r["edge_sigma"])))
    acct = None
    try:
        from app.signals import ledger
        acct = await asyncio.wait_for(ledger.equity(), timeout=8)
    except Exception:  # noqa: BLE001
        pass
    try:
        await asyncio.wait_for(mark_downtrends(trades), timeout=15)
    except Exception as e:  # noqa: BLE001
        logger.warning("downtrend check unavailable, full size: %s", str(e) or type(e).__name__)
    plan = capital_plan(trades, (acct or {}).get("equity"), paused_books(acct))
    if acct:
        plan["account"] = acct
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
        "session": "today" if is_open else next_session(), "context": ctx, "jev": jh,
        "rules_period": rules.config().get("period"), "rules_note": rules.config().get("note"),
        "trades": trades, "watch": watch[:25], "all_calls": rows, "capital_plan": plan,
        "fear_paper": fear_paper(rows, ctx, jh["ok"]),
        "learning": {k: v for k, v in (learn or {}).items() if not k.startswith("_") and k != "memory"} or None,
        "sell_model": {**sell_model[1], "how": limitlearn.HOW},
        "market_condition": next((t["open_condition"] for t in trades if t.get("open_condition")
                                  and "nifty_max_gap_pct" in t["open_condition"]), None),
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


def charges(value: float) -> float:
    """Rupee charges for one intraday short of `value` (sell at the open, buy back by 15:15), 2026 NSE rates.
    Brokerage per order = min(FIOS_BROKERAGE_CAP, FIOS_BROKERAGE_PCT% of the order): 0.03% capped at Rs 20
    by default (discount-broker intraday plans). A flat Rs 20 per order broker: FIOS_BROKERAGE_PCT=100."""
    import os
    pct = float(os.getenv("FIOS_BROKERAGE_PCT", "0.03")) / 100
    cap = float(os.getenv("FIOS_BROKERAGE_CAP", "20"))
    brk = 2 * min(cap, pct * value)
    txn, sebi = 0.0000297 * 2 * value, 0.000001 * 2 * value   # NSE transaction charge, SEBI fee
    stt, stamp = 0.00025 * value, 0.00003 * value             # STT on the sell, stamp duty on the buy
    return brk + stt + txn + sebi + stamp + 0.18 * (brk + txn + sebi)


COST_BUDGET_PCT = 0.186  # backtest charges 0.136%; FIOS's edge still held with 0.05% more (scripts/bt_final.py)


def delivery_charges(value: float) -> float:
    """Rupee charges for one delivery (CNC) round trip of `value` in a stock: buy, hold, sell. STT 0.1% on
    both sides, stamp 0.015% on the buy, depository (DP) charge ~Rs 15.93 per stock sold, brokerage as
    charges(). Used to score the fear-day paper test as it would really be traded."""
    import os
    pct = float(os.getenv("FIOS_BROKERAGE_PCT", "0.03")) / 100
    cap = float(os.getenv("FIOS_BROKERAGE_CAP", "20"))
    brk = 2 * min(cap, pct * value)
    txn, sebi = 0.0000297 * 2 * value, 0.000001 * 2 * value
    return brk + 0.002 * value + txn + sebi + 0.00015 * value + 15.93 + 0.18 * (brk + txn + sebi)


# ── High-VIX days (the SELL 1D rule sits out) ──
# scripts/bt_fear_regime.py + bt_fear_buys.py (11 Dec 2026): no idea for these days passed the bar. Gold
# lost ~14% in both 2026 fear stretches; overnight Nifty and shorting lost after costs. FIOS's BUY 5D
# calls (top 5 by news velocity, delivery, 5 sessions) made +0.28% a basket after charges, t 0.54: not
# proven, so they are PAPER-recorded by the ledger (no orders) to build a live record before any money.
FEAR_PICKS = 5
FEAR_BACKTEST = {"baskets": 25, "net_avg_pct": 0.275, "t": 0.54, "win_rate": 0.52,
                 "note": "Dec 2025 - Dec 2026 replay, delivery charges at Rs 3,000 a stock; first half lost, second half won"}
IDLE_TIP = ("Idle-money tip: cash not needed for trading can sit in a liquid ETF (e.g. LIQUIDBEES, about 6% a "
            "year, near-zero risk; many brokers let you pledge it as margin). Tested for high-fear days and "
            "rejected: gold (-14% in both 2026 fear stretches), Nifty overnight, shorting.")


def fear_vix_limit() -> float | None:
    return ((((rules.config().get("calls") or {}).get("SELL 1D") or {}).get("rule") or {}).get("vix"))


def fear_paper(rows: list[dict], ctx: dict, jev_ok: bool) -> dict:
    """The fear-day paper basket: on a session the VIX filter blocks, FIOS's BUY 5D calls ranked by news
    velocity (as in scripts/bt_fear_buys.py). Paper only: never orders, never part of the capital plan."""
    lim, vp = fear_vix_limit(), ctx.get("vix_pct")
    active = lim is not None and vp is not None and vp > lim
    out = {"active": active, "vix_pct": vp, "vix_limit": lim, "backtest": FEAR_BACKTEST, "picks": []}
    if not active:
        return out
    if not jev_ok:
        out["why_none"] = "Jev unavailable: the backtest rows were built with Jev's headline weights"
        return out
    buys = [r for r in rows if r.get("horizon_days") == 5 and r.get("action") in ("BUY", "STRONG BUY")
            and (r.get("signal") or {}).get("satellite_share", 0) <= 0.5]
    buys.sort(key=lambda r: -((r.get("features") or {}).get("velocity") or 0))
    out["picks"] = [{"ticker": r["ticker"], "name": r["name"], "action": r["action"], "net": r["signal"]["net"],
                     "velocity": (r.get("features") or {}).get("velocity"), "ref_price": r.get("price"),
                     "drivers": r.get("drivers", [])[:1]} for r in buys[:FEAR_PICKS]]
    return out


def pre_from_closes(closes: dict[str, list[float]], first_seen: datetime, session: str, side: int,
                    sigma_d: float) -> float | None:
    """The SELL 1D model's 'pre' input exactly as its training data has it (scripts/bt_run.py): the move from
    the last close at or before the news to the last close before the session, in sigmas, our way positive.
    None when the bars don't cover it."""
    if not sigma_d:
        return None
    fs = first_seen.astimezone(IST)
    days = sorted(d for d in closes if d < session)
    if not days:
        return None
    ref = next((d for d in reversed(days)
                if datetime.strptime(d + " 15:30", "%Y-%m-%d %H:%M").replace(tzinfo=IST) <= fs), None)
    if ref is None or not closes[ref][3] or not closes[days[-1]][3]:
        return None
    return round(side * math.log(closes[days[-1]][3] / closes[ref][3]) / sigma_d, 3)


async def _pre_close(b: dict, ev_full: dict, sigma_d: float, live_pre, is_open: bool):
    """Before the open (when the model's orders are placed) use the training definition; during the session
    keep the live reaction (the model is not used for new orders then)."""
    if is_open or not b.get("events"):
        return live_pre
    ev = ev_full.get(b["events"][0]["event_id"]) or {}
    try:
        fs = datetime.fromisoformat(ev["first_seen"])
        closes = await market.daily_ohlc(STOCK_BY_TICKER[b["ticker"]].yahoo, "3mo")
        side = 1 if b["net"] > 0 else -1
        got = pre_from_closes(closes, fs, market.session_cutoff(), side, sigma_d)
    except Exception:  # noqa: BLE001
        return live_pre
    return got if got is not None else live_pre


def _learn_raw(b: dict, ev: dict | None, ctx: dict, sigma_d: float, pre_sig, now: datetime) -> dict:
    """The SELL 1D model's inputs for one call, as in its training data (scripts/bt_run.py lead_feats):
    'pre' is the move since the news in sigmas, our way positive, up to now (before the open: to the
    previous close)."""
    jm, age = None, None
    if ev:
        moves = []
        for it in (ev.get("items") or [])[:6]:
            a = jev._answers.get(jev._key(it.get("title", ""), ev.get("driver", ""), ev.get("direction", 0)))
            if a and a.get("moves_india") is not None:
                moves.append(float(a["moves_india"]))
        jm = round(sum(moves) / len(moves), 3) if moves else None
        try:
            age = round((now - datetime.fromisoformat(ev["first_seen"])).total_seconds() / 3600, 1)
        except Exception:  # noqa: BLE001
            age = None
    st = STOCK_BY_TICKER.get(b["ticker"])
    return {"vix_pct": ctx.get("vix_pct"), "nifty_tr5": ctx.get("nifty_tr5"), "nifty_tr20": ctx.get("nifty_tr20"),
            "net": b["net"], "vel": (ev or {}).get("velocity"), "jev": jm, "sig": sigma_d,
            "pre": pre_sig if pre_sig is not None else 0.0, "age": age, "nev": len(b.get("events") or []),
            "pub": (ev or {}).get("sources"), "lint": (ev or {}).get("intensity"),
            "sector": st.sector if st else "?", "driver": (ev or {}).get("driver"),
            "pc": b.get("prev_close") or b.get("price")}


BOOKS = ("rule", "learner")
BOOK_NAME = {"rule": "old rule", "learner": "self-learning model"}
MONTH_STOP = 0.06  # account down 6% since the 1st: paper only until next month (scripts/bt_live_split.py)


def _merge_books(rows: list[dict]) -> None:
    """SELL 1D runs two books side by side, half the money each (scripts/bt_live_split.py, live-code replay Jul 2022-
    Dec 2026 with Jev on the SELL news of every day: Rs15k -> Rs26.8k at 2x with the -6% month stop, worst fall 15.6%,
    4 of 5 years up; neighbouring settings in scripts/bt_live_sensitivity.py all end Rs21.7k-29.2k):
    'rule' = this month's re-picked old rule (market order in the pre-open auction, Nifty-gap check),
    'learner' = the self-learning model's SELL LIMIT orders. A stock either book picks is tradable."""
    for r in rows:
        rb = r.get("rule_book")
        if rb is None:
            continue
        bks = []
        if rb["on"]:
            bks.append("rule")
        if r.get("limit") and r.get("tradable"):
            bks.append("learner")
        r["books"] = bks
        if "rule" in bks:
            r["open_condition"] = rb["open_condition"]
            if "learner" not in bks:
                r["rank"] = rb["rank"]
        if bks:
            r["tradable"], r["blocked_by"] = True, []
        else:
            r["tradable"] = False
            r["blocked_by"] = list(dict.fromkeys(list(r["blocked_by"]) + [f"old rule: {b}" for b in rb["blocked_by"]
                                                                          if b not in r["blocked_by"]]))


def _book(o: dict) -> str:
    return o.get("book") or ("learner" if o.get("order_type") == "LIMIT" else "rule")


def paused_books(acct: dict | None) -> dict[str, str]:
    """book -> why it trades on paper only today (the orders are recorded and scored, with no money)."""
    acct = acct or {}
    out: dict[str, str] = {}
    mp = acct.get("month_pct")
    if mp is not None and mp <= -MONTH_STOP * 100:
        why = (f"month stop: the account is {mp:+.1f}% since the 1st (stop at -{MONTH_STOP * 100:.0f}%), "
               "paper only until next month")
        return {b: why for b in BOOKS}
    for b, k in (acct.get("kill") or {}).items():
        if k.get("on"):
            out[b] = (f"kill switch: only {k['wins']} of the {BOOK_NAME.get(b, b)}'s last 20 trades won (needs 9), "
                      "paper only until it recovers")
    return out


DOWNTREND_SIZE = 0.5
DOWNTREND_WHY = ("half size: the stock is already in a downtrend (yesterday's close < 20-day average < 50-day "
                 "average); shorting a stock that has already fallen lost money in 2022-24, and half size kept the "
                 "same profit with about a third less worst fall on Jan 2025 - Dec 2026 (scripts/bt_meta.py)")


def is_downtrend(closes: list[float]) -> bool | None:
    """Close < EMA20 < EMA50 at the last close given (as scripts/bt_fullfeed.Px; None under 60 closes)."""
    if len(closes) < 60:
        return None
    e20 = e50 = None
    for c in closes:
        e20 = c if e20 is None else e20 + 2 / 21 * (c - e20)
        e50 = c if e50 is None else e50 + 2 / 51 * (c - e50)
    return closes[-1] < e20 < e50


async def mark_downtrends(trades: list[dict]) -> None:
    """Set t['downtrend'] on SELL 1D trades from daily closes before today (IST)."""
    today = datetime.now(IST).date().isoformat()
    day = [t for t in trades if t.get("horizon_days") == 1 and "SELL" in t.get("action", "")]

    async def one(t):
        st = STOCK_BY_TICKER.get(t["ticker"])
        if not st:
            return
        async with market._client() as client:
            res = await market._chart(client, st.yahoo, "2y", "1d", 3 * 3600)
        if res:
            t["downtrend"] = is_downtrend([c for d, c in market._dated_closes(res) if d < today])

    await asyncio.gather(*[one(t) for t in day], return_exceptions=True)


def capital_plan(trades: list[dict], equity: float | None = None, paused: dict[str, str] | None = None) -> dict:
    """Exact orders for the account at 2x intraday margin (FIOS_LEVERAGE). Capital = the account's current
    equity (₹15,000 start + closed-trade P&L from the ledger), so position size grows as it earns.
    Intraday buying power is split between the two SELL 1D books (FIOS_RULE_SHARE of it to the old rule, the
    rest to the self-learning model); each book splits its half equally across its orders, whole shares
    only. A book with no order that day leaves its half unused, as tested. A stock whose one share costs
    more than its slice is skipped (not replaced). A paused book's orders are paper only."""
    import os
    capital = float(equity) if equity else float(os.getenv("FIOS_CAPITAL", "15000"))
    lev = float(os.getenv("FIOS_LEVERAGE", "2"))
    share = min(1.0, max(0.0, float(os.getenv("FIOS_RULE_SHARE", "0.5"))))
    shares = {"rule": share, "learner": 1 - share}
    paused = paused or {}
    # keep 5% of the margin free: the open can print above the last quote, and a broker rejects an order
    # that needs more margin than is free (FIOS_MARGIN_USE overrides)
    use = min(1.0, max(0.5, float(os.getenv("FIOS_MARGIN_USE", "0.95"))))
    day = [t for t in trades if t["horizon_days"] == 1]
    if not day:
        return {"capital": capital, "leverage": lev, "orders": [], "note": "no intraday trade today",
                "paused": paused, "book_share": shares}
    per_book: dict[str, list[dict]] = {}
    for t in day:
        for b in (t.get("books") or ["learner" if t.get("limit") else "rule"]):
            per_book.setdefault(b, []).append(t)
    orders, allocs = [], {}
    for t in day:
        t["orders"] = []
    for b in BOOKS:
        lst = per_book.get(b, [])
        if not lst:
            continue
        alloc = capital * lev * use * shares[b] / len(lst)
        allocs[b] = round(alloc)
        for t in lst:
            px = t.get("price") or 0
            w = DOWNTREND_SIZE if t.get("downtrend") and "SELL" in t["action"] else 1.0
            qty = int(alloc * w // px) if px else 0
            side = "SELL" if "SELL" in t["action"] else "BUY"
            o = {"ticker": t["ticker"], "side": side, "qty": qty, "price": px, "book": b,
                 "value": round(qty * px), "stop_pct": t["plan"].get("stop_pct")}
            if w < 1:
                o["size"], o["size_why"] = w, DOWNTREND_WHY
            lim = t.get("limit") if b == "learner" else None
            if lim:
                o.update(order_type="LIMIT", limit_price=lim["price"], limit_gap_pct=lim["gap_pct"],
                         any_open=lim.get("any_open", False))
            if qty < 1:
                o["skip"] = f"one share (₹{px:,.0f}) costs more than this trade's ₹{alloc * w:,.0f} slice"
            else:
                sp = (t["plan"].get("stop_pct") or 0) / 100
                base = max(px, lim["price"]) if lim and not lim.get("any_open") else px
                o["stop_price"] = round(base * (1 + sp) if side == "SELL" else base * (1 - sp), 2)
                o["max_loss_rs"] = round(qty * base * sp)
                o["charges_rs"] = round(charges(qty * px), 2)
                if paused.get(b):
                    o["skip"], o["paper"] = paused[b], True
            t["orders"].append(o)
            orders.append(o)
    for t in day:
        t["order"] = t["orders"][0] if t["orders"] else None
    live = [o for o in orders if not o.get("skip")]
    val = sum(o["value"] for o in live)
    chg = sum(o.get("charges_rs", 0) for o in live)
    chg_pct = round(chg / val * 100, 3) if val else None
    cost_check = None
    if chg_pct is not None and chg_pct > COST_BUDGET_PCT:
        cost_check = (f"Your broker's charges are {chg_pct:.2f}% a trade; FIOS's edge only survives up to about "
                      f"{COST_BUDGET_PCT:.2f}% (backtest). Use an intraday plan charging 0.03% capped at Rs 20 per "
                      f"order, or these trades lose money on average.")
    return {"charges_rs": round(chg, 2), "charges_pct": chg_pct, "cost_check": cost_check,
            "capital": capital, "leverage": lev, "buying_power": capital * lev, "margin_use": use,
            "per_trade": max(allocs.values(), default=0), "per_trade_by_book": allocs,
            "book_share": shares, "paused": paused,
            "orders": orders, "exposure": sum(o["value"] for o in live),
            "worst_case_rs": sum(o.get("max_loss_rs", 0) for o in live),
            "how": " ".join(x for x in (
                RULE_HOW if any(o.get("book") == "rule" for o in live) else "",
                limitlearn.ORDER_HOW if any(o.get("order_type") == "LIMIT" for o in live) else "",
                SPLIT_HOW) if x)}


RULE_HOW = ("OLD RULE orders: MIS (intraday) market sell orders in the 09:00-09:08 pre-open auction so you fill at "
            "the official open; SL-M stop at the shown price; square off by 15:15.")
SPLIT_HOW = ("Money: half of the buying power goes to the old rule's picks, half to the self-learning model's; a book "
             "with no pick today leaves its half unused (as tested). A stock both books pick gets two orders. A stock "
             "already in a downtrend gets half its slice; the other half stays unused.")


def _apply_rank(rows: list[dict], tilt=None) -> None:
    """Rules may cap a call type to the top-k calls of the day by a lead-event feature
    (backtest: SELL 1D, top 5 by news velocity). Calls below the cut become watch-only.
    tilt: ticker -> [-1, 1] from the background learner (SELL 1D only); ranks by velocity x (1 + tilt).
    It only reorders calls that already passed every filter: it never adds or removes one."""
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
        use = tilt if (tilt and ct == "SELL 1D" and feat == "velocity") else None

        def score(r):
            v = (r["features"].get(feat) if feat != "edge" else abs(r["edge_sigma"])) or 0
            return v * (1 + use(r["ticker"])) if use else v
        lst.sort(key=lambda r: -score(r))
        for i, r in enumerate(lst):
            r["rank"] = {"by": feat, "position": i + 1, "of": len(lst), "top": k,
                         "value": r["features"].get(feat)}
            if use:
                r["rank"].update(tilt=round(use(r["ticker"]), 2), score=round(score(r), 3))
            if i >= k:
                r["tradable"] = False
                how = f"news {feat} x sector track record" if use else f"news {feat}"
                r["blocked_by"] = r["blocked_by"] + [f"ranked #{i + 1} by {how} (only the top {k} a day held up in testing)"]


def seed(s: str) -> int:
    return int(hashlib.sha1(s.encode()).hexdigest()[:8], 16)


# Late entry (scripts/bt_late_entry.py, 5-minute bars, last ~60 sessions, calm days): the morning list
# entered at the open made +0.14% a day; at 09:30 +0.11%; by 10:00 ~0; after 11:00 it lost.
LATE_OK, LATE_LAST = (9, 30), (9, 45)


def today_decision(pb: dict, status: dict | None, now: datetime | None = None) -> dict:
    """One answer for 'should I trade right now, and what?', from the clock, the day's locked list and
    the tested rules. state: trade | late_ok | late_small | too_late | no_trade | provisional | closed."""
    t = (now or datetime.now(timezone.utc)).astimezone(IST)
    hm = (t.hour, t.minute)
    status = status or {}
    final = status.get("state") == "final"
    orders = [o for o in ((status.get("orders") if final else None) or (pb.get("capital_plan") or {}).get("orders", []))
              if not o.get("skip")]
    ctx = pb.get("context") or {}
    gap = ctx.get("nifty_gap")
    lim = ((((rules.config().get("calls") or {}).get("SELL 1D") or {}).get("rule") or {}).get("ngap"))
    why_none = None
    paused = (pb.get("capital_plan") or {}).get("paused") or {}
    if not orders:
        blocks: dict[str, int] = {}
        for c in pb.get("all_calls", []):
            if c.get("horizon_days") == 1 and "SELL" in c.get("action", ""):
                for b in c.get("blocked_by", []):
                    k = b.split(" (")[0]
                    blocks[k] = blocks.get(k, 0) + 1
        why_none = max(blocks, key=blocks.get) if blocks else "no stock has a strong enough SELL signal"
        papers = [o for o in ((pb.get("capital_plan") or {}).get("orders") or []) if o.get("paper")]
        if papers:
            why_none = papers[0]["skip"] + f" ({len(papers)} paper orders recorded)"
        jh = pb.get("jev") or {}
        if jh and not jh.get("ok", True):
            why_none = ("Jev is off" if not jh.get("on") else
                        f"Jev has judged only {jh.get('judged')} of {jh.get('wanted')} key headlines") + \
                       " and FIOS has no edge without Jev's headline check"
    out = {"orders": orders, "count": len(orders), "final": final, "locked_at": status.get("locked_at")}
    vlim, vp = fear_vix_limit(), ctx.get("vix_pct")
    if not orders and vlim is not None and vp is not None and vp > vlim:
        out["idle_tip"] = IDLE_TIP
        fp = pb.get("fear_paper") or {}
        if fp.get("picks"):
            out["idle_tip"] += (f" Paper test running: FIOS records today's {len(fp['picks'])} BUY 5-day calls and "
                                "scores them after 5 sessions with delivery charges. No orders: it is not proven yet.")
    weekday = tradingdays.is_trading_day(t)
    if not weekday or hm >= (15, 30) or hm < (8, 0):
        when = pb.get("session") or "the next session"
        n_st = len({o["ticker"] for o in orders})
        msg = (f"{len(orders)} orders in {n_st} stocks lined up for {when} (provisional)" if orders
               else f"Probably no trade for {when}: {why_none}")
        hol = tradingdays.holiday(t) if t.weekday() < 5 else None
        return {**out, "state": "closed", "headline": f"NSE holiday: {hol}" if hol else "Market closed",
                "detail": f"{msg}. The list locks at 08:45 IST; open FIOS between 08:45 and 09:05."}
    if not orders:
        return {**out, "state": "no_trade", "headline": "NO TRADE today",
                "detail": f"{why_none}. Sitting out is part of the tested rule: it avoided the losing months."}
    # the Nifty-gap check belongs to the old rule's orders only; the model's limit price is its own opening condition
    has_rule = any(_book(o) == "rule" for o in orders)
    if not has_rule:
        lim = None
    if gap is not None and lim is not None and gap > lim:
        kept = [o for o in orders if _book(o) == "learner"]
        if not kept:
            return {**out, "state": "no_trade", "headline": "NO TRADE today",
                    "detail": f"Nifty opened {gap * 100:+.2f}%, above the old rule's +{lim * 100:.1f}% limit: shorts "
                              "lost on gap-up days."}
        orders = kept
        out.update(orders=orders, count=len(orders), rule_skipped=f"Nifty opened {gap * 100:+.2f}% (> +{lim * 100:.1f}%): "
                                                                     "the old rule's orders are off today")
        has_rule, lim = False, None
    limit_mode = any(o.get("order_type") == "LIMIT" for o in orders)
    pc = ctx.get("nifty_prev_close")
    out["skip_if_nifty_above"] = round(pc * (1 + lim), 1) if (pc and lim is not None) else None
    gap_note = (f" One check first: if Nifty's pre-open price (09:07) is above {out['skip_if_nifty_above']:,} "
                f"(+{lim * 100:.1f}% on yesterday's {pc:,}), skip the OLD RULE orders"
                + (" (the model's LIMIT orders stay)." if limit_mode else ".") if out["skip_if_nifty_above"] else "")
    if paused:
        gap_note += " Paper only today: " + "; ".join(sorted(set(paused.values()))) + "."
    cost = (pb.get("capital_plan") or {}).get("cost_check")
    if cost:
        gap_note += " WARNING: " + cost
    if hm < (8, 45):
        return {**out, "state": "provisional", "headline": f"{len(orders)} trades lined up (provisional)",
                "detail": "The list can still change with news until 08:45, then it locks. Come back at 08:45." + gap_note}
    if limit_mode and hm < (9, 8):
        n_lim = sum(o.get("order_type") == "LIMIT" for o in orders)
        n_mkt = len(orders) - n_lim
        head = (f"TRADE: place {n_lim} SELL LIMIT" + (f" + {n_mkt} market sell" if n_mkt else "") + " orders now")
        return {**out, "state": "trade", "headline": head,
                "detail": "In the 09:00-09:07 pre-open window: the MODEL's MIS SELL LIMIT orders at the limit prices "
                          "and quantities below (each fills at the official open only if the stock opens at or above "
                          "its limit; unfilled = no trade)"
                          + ("; the OLD RULE's MIS market sell orders at the quantities below" if n_mkt else "")
                          + ". After a fill, SL-M stop at the shown % above your fill. Square off by 15:15." + gap_note}
    if limit_mode and hm < LATE_OK:
        return {**out, "state": "late_ok", "headline": f"LATE: {len(orders)} SELL LIMIT orders",
                "detail": "The pre-open window is closed. A stock that opened below its limit has no trade today. For "
                          "one that opened at or above its limit, a SELL LIMIT at that price now fills at the market "
                          "(tested only for the open: expect a little less). SL-M stop from your fill, square off by 15:15."}
    if hm < (9, 8):
        return {**out, "state": "trade", "headline": f"TRADE: place {len(orders)} short orders now",
                "detail": "MIS sell orders in the 09:00-09:08 pre-open auction, at the quantities below, each with its "
                          "SL-M stop. Square off by 15:15." + gap_note}
    if hm < (9, 15):
        return {**out, "state": "trade", "headline": f"TRADE at 09:15: {len(orders)} short orders",
                "detail": "The pre-open window has closed: place MIS market sell orders right at 09:15, with the "
                          "SL-M stops below. Square off by 15:15." + gap_note}
    if hm < LATE_OK:
        return {**out, "state": "late_ok", "headline": f"LATE but still fine: enter the {len(orders)} shorts now",
                "detail": "Entered by 09:30 the list kept most of its edge in testing. Market orders now, SL-M stops "
                          "from your fill price, square off by 15:15. The day's charges are shown per order."}
    if hm < LATE_LAST:
        return {**out, "state": "late_small", "headline": "LATE: most of the edge is gone",
                "detail": "Entered between 09:30 and 09:45 the list kept only a small edge in testing. Enter only if "
                          "you accept that; after 09:45, skip the day."}
    if hm < (15, 15):
        return {**out, "state": "too_late", "headline": "TOO LATE to enter today",
                "detail": "Entered after 09:45 the morning list had no edge in testing (after 11:00 it lost). "
                          "If you already hold today's positions: keep the stops and square off by 15:15. The day's charges are shown per order."}
    return {**out, "state": "too_late", "headline": "Square off now",
            "detail": "Close all of today's intraday positions before 15:20."}
