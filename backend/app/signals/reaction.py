"""Market reaction: how every FIOS stock, theme and sector actually moved today, next to what FIOS read in the
news. Shows moves FIOS does not trade (a good-news jump in textile exporters, say) so they are visible, and the
gap-up fade paper idea: a short from the open on stocks that opened 4%+ up (scripts/bt_gap_fade.py: +0.65% a
trade after charges on 2022-2024, only +0.2% and not significant on 2025-2026, so it is shown, never traded).

Quotes for the whole universe take ~20-40 s (Yahoo, 4 at a time), so the route serves the last build and
refreshes in the background every REFRESH seconds.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from app.signals import market
from app.signals.drivers import DRIVERS
from app.signals.universe import STOCK_BY_TICKER

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
REFRESH = 120.0
GAP_FADE = 0.04  # open at least 4% above the previous close
FADE_COST_PCT = 0.14  # charges + exit slip of an intraday short, as a % of the order

_state: dict = {"at": 0.0, "data": None, "task": None}


def _themes() -> dict[str, str]:
    """Theme tags the news drivers act on (textile_export, shrimp_export, omc, ...) -> a readable name."""
    out = {}
    for d in DRIVERS:
        for imp in d.impacts:
            if imp.target.startswith("tag:"):
                tag = imp.target[4:]
                out.setdefault(tag, tag.replace("_", " ").replace("omc", "oil marketing").replace("cgd", "city gas"))
    return out


def _fmt(x: float | None) -> float | None:
    return None if x is None else round(x * 100, 2)


def summarise(quotes: dict[str, dict], board: dict[str, dict], today: str) -> dict:
    """Pure: quotes {ticker: quote} + FIOS board {ticker: signal} -> the reaction view."""
    rows = []
    for t, q in quotes.items():
        s = STOCK_BY_TICKER.get(t)
        pc, op, px = q.get("prev_close"), q.get("day_open"), q.get("price")
        if not s or not (pc and op and px) or q.get("bar_day") != today:
            continue
        b = board.get(t) or {}
        ev = (b.get("events") or [{}])[0]
        net = b.get("net")
        rows.append({"ticker": t, "name": s.name, "sector": s.sector, "tags": list(s.tags),
                     "gap": op / pc - 1, "now": px / pc - 1, "since_open": px / op - 1,
                     "high": (q.get("day_high") or px) / pc - 1, "low": (q.get("day_low") or px) / pc - 1,
                     "net": net, "conflicted": bool(b.get("conflicted")), "news": ev.get("label")})
    if not rows:
        return {"session": today, "stocks": 0, "note": "no prices for today's session yet (before 09:15 or a holiday)"}

    def group(key_rows: dict[str, list[dict]], min_n: int) -> list[dict]:
        out = []
        for k, rs in key_rows.items():
            if len(rs) < min_n:
                continue
            g = sum(r["gap"] for r in rs) / len(rs)
            n = sum(r["now"] for r in rs) / len(rs)
            top = max(rs, key=lambda r: abs(r["now"]))
            out.append({"name": k, "stocks": len(rs), "gap_pct": _fmt(g), "now_pct": _fmt(n), "faded_pct": _fmt(n - g),
                        "top": f"{top['ticker']} {top['now'] * 100:+.1f}%"})
        return sorted(out, key=lambda x: -max(abs(x["now_pct"] or 0), abs(x["gap_pct"] or 0)))  # incl. jumps that faded

    by_sector: dict[str, list[dict]] = {}
    by_theme: dict[str, list[dict]] = {}
    names = _themes()
    for r in rows:
        by_sector.setdefault(r["sector"], []).append(r)
        for tg in r["tags"]:
            if tg in names:
                by_theme.setdefault(names[tg], []).append(r)

    def view(r: dict) -> dict:
        read = None
        if r["net"] is not None and abs(r["net"]) >= 0.3:
            read = "good news" if r["net"] > 0 else "bad news"
        agree = None
        if read and abs(r["now"]) >= 0.01:
            agree = (r["net"] > 0) == (r["now"] > 0)
        return {"ticker": r["ticker"], "name": r["name"], "sector": r["sector"], "gap_pct": _fmt(r["gap"]),
                "now_pct": _fmt(r["now"]), "since_open_pct": _fmt(r["since_open"]), "high_pct": _fmt(r["high"]),
                "fios_read": read or ("mixed news" if r["conflicted"] else None), "fios_net": r["net"],
                "fios_agrees": agree, "news": r["news"]}

    movers = sorted(rows, key=lambda r: -r["now"])
    fades = [r for r in rows if r["gap"] >= GAP_FADE]
    fade_view = [{**view(r), "short_from_open_pct": round(-r["since_open"] * 100 - FADE_COST_PCT, 2)} for r in
                 sorted(fades, key=lambda r: -r["gap"])]
    return {
        "session": today, "stocks": len(rows),
        "breadth": {"up": sum(r["now"] > 0 for r in rows), "down": sum(r["now"] < 0 for r in rows),
                    "avg_gap_pct": _fmt(sum(r["gap"] for r in rows) / len(rows)),
                    "avg_now_pct": _fmt(sum(r["now"] for r in rows) / len(rows))},
        "themes": group(by_theme, 2)[:10], "sectors": group(by_sector, 3),
        "up": [view(r) for r in movers[:8]], "down": [view(r) for r in movers[::-1][:8]],
        "gap_fade": {"rule": f"opened {GAP_FADE * 100:.0f}%+ above yesterday's close: short at the open, buy back at 15:15",
                     "status": "paper idea only, not a FIOS trade",
                     "backtest": "2022-24: +0.65% a trade after charges (521 trades); 2025-26: +0.20% (454), "
                                 "not significant; 2025 alone lost",
                     "stocks": fade_view,
                     "avg_pct": round(sum(x["short_from_open_pct"] for x in fade_view) / len(fade_view), 2) if fade_view else None},
    }


async def _build() -> dict:
    from app.signals.runner import get_runner, market_status

    snap = get_runner().snapshot or {}
    board = {b["ticker"]: b for b in snap.get("board", [])}
    syms = {t: s.yahoo for t, s in STOCK_BY_TICKER.items()}
    q = await market.quotes(list(syms.values()), ttl=REFRESH)
    by_t = {t: q[y] for t, y in syms.items() if y in q}
    today = datetime.now(IST).strftime("%Y-%m-%d")
    out = summarise(by_t, board, today)
    out.update(built_at=datetime.now(timezone.utc).isoformat(), market=market_status(),
               signals_at=snap.get("generated_at"))
    return out


async def _refresh() -> None:
    try:
        _state["data"] = await _build()
        _state["at"] = time.time()
    except Exception as e:  # noqa: BLE001
        logger.warning("market reaction build failed: %s", str(e) or type(e).__name__)
    finally:
        _state["task"] = None


QUIET = ((8, 0), (9, 16))  # IST: the plan is recorded and locked then; 166 quotes could trip Yahoo's limit


async def view(wait: float = 45.0, now: datetime | None = None) -> dict:
    """The last build; starts a refresh when it is older than REFRESH. The very first call waits for it.
    Fetches nothing between 08:00 and 09:16 IST, so this panel can never rate-limit the lock's prices."""
    t = (now or datetime.now(IST)).astimezone(IST)
    if QUIET[0] <= (t.hour, t.minute) < QUIET[1]:
        return {**(_state["data"] or {}), "note": "paused 08:00-09:16 while FIOS records and locks the day's list",
                "age_s": round(time.time() - _state["at"]) if _state["at"] else None}
    if time.time() - _state["at"] > REFRESH and _state["task"] is None:
        _state["task"] = asyncio.create_task(_refresh())
    if _state["data"] is None and _state["task"] is not None:
        try:
            await asyncio.wait_for(asyncio.shield(_state["task"]), timeout=wait)
        except asyncio.TimeoutError:
            return {"building": True, "note": "fetching prices for every FIOS stock, try again in a few seconds"}
    return {**(_state["data"] or {}), "age_s": round(time.time() - _state["at"]) if _state["at"] else None}
