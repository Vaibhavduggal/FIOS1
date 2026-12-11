"""The candidate pool: every SELL 1D trade FIOS could have taken each day, and what it would have made.

Each trading day, at the lock (08:45 IST, or rebuilt as of 08:45 when nobody looked), FIOS writes down
every stock its news model calls SELL for the day - the ones it trades, the ones a filter blocked,
the ones cut by the top-k limit - with the features the rule uses. During the session, stocks that
only qualify on news after the lock are added as "post-lock" candidates with the price at the time.
After the close every candidate is scored (open -> close; post-lock: noted price -> close).

Learning: at the start of each month FIOS re-picks its SELL 1D rule (signal floor, top-k, VIX and
Nifty filters) on all scored days before that month - the backtest year (data/pool_seed.json) plus
every live day since - by the same day-clustered t-stat as scripts/bt_walkforward.py. That monthly
re-pick is exactly the process that earned +0.076%/day on months it had not seen (t 2.01), so the
live rule keeps tracking what works without anyone editing code. The rule only changes once a month,
never on a single day's result.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path

from app.signals import ledger, market
from app.signals.universe import STOCK_BY_TICKER

logger = logging.getLogger("fios.pool")

COST = 0.00136  # as in scripts/bt_walkforward.py
GRID = {"min_net": [0.3, 0.5], "k": [3, 5, 99], "vix": [None, 0.5, 0.66, 0.8],
        "ngap": [None, 0.0, 0.003], "trend": [None, 0.0, 0.01]}
CANDS = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
K_CAP = 5  # a small account splits its buying power across at most 5 shorts (trader_sim k_cap)
POST_GAP = 900
_SEED_PATH = Path(__file__).with_name("data") / "pool_seed.json"

_seed: dict | None = None
_mem: dict[str, dict] = {}
_rule: dict[str, dict] = {}
_last_post: dict[str, float] = {}
_rule_miss: dict[str, float] = {}
_summary: tuple[float, dict] | None = None


def seed() -> dict:
    global _seed
    if _seed is None:
        try:
            _seed = json.loads(_SEED_PATH.read_text())
        except Exception:  # noqa: BLE001
            _seed = {"days": {}}
    return _seed


# ───────────────────────── the rule-picking process (pure) ─────────────────────────

def day_return(d: dict, p: dict) -> float:
    """Average after-cost return of the day's shorts under rule p; 0 when the rule trades nothing."""
    c = d.get("cands") or []
    if not c:
        return 0.0
    if p["vix"] is not None and d.get("vix_pct") is not None and d["vix_pct"] > p["vix"]:
        return 0.0
    if p["ngap"] is not None and d.get("ngap") is not None and d["ngap"] > p["ngap"]:
        return 0.0
    if p["trend"] is not None and d.get("nifty_tr5") is not None and d["nifty_tr5"] > p["trend"]:
        return 0.0
    sel = [x for x in c if abs(x["net"]) >= p["min_net"] and x.get("r_oc") is not None]
    sel = sorted(sel, key=lambda x: -(x.get("vel") or 0))[:p["k"]]
    if not sel:
        return 0.0
    return sum(-x["r_oc"] - COST for x in sel) / len(sel)


def tstat(x: list[float]) -> float:
    n = len(x)
    if n < 3:
        return 0.0
    m = sum(x) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in x) / (n - 1))
    return m / (sd / math.sqrt(n)) if sd > 0 else 0.0


def pick(days: dict[str, dict], before: str | None = None) -> dict:
    """Best rule on all days before `before` (YYYY-MM or YYYY-MM-DD; None = all days)."""
    use = [days[d] for d in sorted(days) if before is None or d < before]
    best, best_key, best_ser = None, None, None
    for p in CANDS:
        ser = [day_return(d, p) for d in use]
        key = (round(tstat(ser), 6), -p["k"])
        if best_key is None or key > best_key:
            best, best_key, best_ser = p, key, ser
    traded = [x for x in best_ser or [] if x != 0]
    return {"rule": best, "past_t": round(best_key[0], 2) if best_key else 0.0, "days": len(use),
            "traded_days": len(traded),
            "avg_day_pct": round(sum(best_ser) / len(best_ser) * 100, 3) if best_ser else None}


# ───────────────────────── live recording ─────────────────────────

def _cand(r: dict) -> dict:
    return {"t": r["ticker"], "net": round(r["signal"]["net"], 3), "vel": r["features"].get("velocity"),
            "ref": r.get("price"), "tradable": r.get("tradable"),
            "why": (r.get("blocked_by") or [None])[0]}


def _sell_1d(pb: dict, floor: float = 0.0) -> list[dict]:
    return [r for r in pb.get("all_calls", []) if r.get("horizon_days") == 1 and "SELL" in r.get("action", "")
            and abs(r["signal"]["net"]) >= floor]


async def _load(day: str) -> dict | None:
    if day in _mem:
        return _mem[day]
    try:
        rec = await ledger._get(f"pool/{day}.json")
    except Exception as e:  # noqa: BLE001
        logger.warning("pool read failed: %s", e)
        raise
    if rec:
        _mem[day] = rec
    return rec


async def observe(pb: dict, rebuild=None, now: datetime | None = None) -> None:
    """Record today's candidates at the lock, then post-lock candidates during the session.
    rebuild: async () -> playbook as of 08:45, used when the first look comes after 09:15."""
    now = now or datetime.now(timezone.utc)
    win = ledger.session_window(now)
    if win not in ("final", "late"):
        return
    t = now.astimezone(ledger.IST)
    day = t.strftime("%Y-%m-%d")
    try:
        rec = await _load(day)
    except Exception:  # noqa: BLE001
        return
    if rec is None:
        src = pb if win == "final" else (await rebuild() if rebuild else None)
        if not src:
            return
        ctx = src.get("context") or {}
        rec = {"date": day, "recorded_at": t.strftime("%H:%M"), "rebuilt": win == "late",
               "vix_pct": ctx.get("vix_pct"), "nifty_tr5": ctx.get("nifty_tr5"),
               "cands": [_cand(r) for r in _sell_1d(src)], "post": [], "settled": False}
        await ledger._put(f"pool/{day}.json", rec)
        _mem[day] = rec
        return
    if win != "late" or (t.hour, t.minute) >= (15, 0) or not (pb.get("market") or {}).get("open"):
        return
    seen = {c["t"] for c in rec["cands"]} | {c["t"] for c in rec.get("post", [])}
    new = [r for r in _sell_1d(pb, 0.3) if r["ticker"] not in seen and r.get("price")]
    if not new or now.timestamp() - _last_post.get(day, 0) < POST_GAP:
        return
    rec["post"] = rec.get("post", []) + [{**_cand(r), "at": t.strftime("%H:%M")} for r in new]
    _last_post[day] = now.timestamp()
    await ledger._put(f"pool/{day}.json", rec)


async def settle(now: datetime | None = None, max_days: int = 400) -> int:
    """Score every finished, unscored day. Returns how many days were settled."""
    now = now or datetime.now(timezone.utc)
    t = now.astimezone(ledger.IST)
    today = t.strftime("%Y-%m-%d")
    done_today = (t.hour, t.minute) >= (15, 45)
    paths = [p for p in await ledger._list("pool/") if p.endswith(".json") and "/rule-" not in p][-max_days:]
    todo = []
    for p in paths:
        day = p.rsplit("/", 1)[-1].removesuffix(".json")
        if day > today or (day == today and not done_today):
            continue
        rec = await _load(day)
        if rec and not rec.get("settled"):
            todo.append(rec)
    if not todo:
        return 0
    nifty = await market.daily_ohlc("^NSEI", "1y")
    nd = sorted(nifty)
    bars: dict[str, dict] = {}
    n = 0
    for rec in todo:
        day = rec["date"]
        if day not in nifty:
            if day < today and (nd and day < nd[-1]):  # not a trading day after all (holiday)
                rec.update(settled=True, holiday=True)
                await ledger._put(f"pool/{day}.json", rec)
            continue
        i = nd.index(day)
        rec["ngap"] = round(nifty[day][0] / nifty[nd[i - 1]][3] - 1, 5) if i > 0 else None
        for c in rec["cands"] + rec.get("post", []):
            st = STOCK_BY_TICKER.get(c["t"])
            if not st:
                continue
            if c["t"] not in bars:
                try:
                    bars[c["t"]] = await market.daily_ohlc(st.yahoo, "1y")
                except Exception:  # noqa: BLE001
                    bars[c["t"]] = {}
            b = bars[c["t"]].get(day)
            if not b or not b[0] or not b[3]:
                continue
            c["r_oc"] = round(b[3] / b[0] - 1, 5)
            if c.get("at") and c.get("ref"):
                c["r_rc"] = round(b[3] / c["ref"] - 1, 5)
        rec["settled"] = True
        await ledger._put(f"pool/{day}.json", rec)
        _mem[day] = rec
        n += 1
    return n


async def live_days() -> dict[str, dict]:
    days = [p.rsplit("/", 1)[-1].removesuffix(".json") for p in await ledger._list("pool/") if "/rule-" not in p]
    sem = asyncio.Semaphore(16)

    async def one(day: str) -> dict | None:
        async with sem:
            return await _load(day)

    recs = await asyncio.gather(*[one(d) for d in days])
    return {d: r for d, r in zip(days, recs) if r and r.get("settled") and not r.get("holiday")}


async def learned(now: datetime | None = None) -> dict | None:
    """This month's SELL 1D rule, re-picked on every scored day before the month (cached per month)."""
    now = now or datetime.now(timezone.utc)
    month = now.astimezone(ledger.IST).strftime("%Y-%m")
    if month in _rule:
        return _rule[month]
    if time.time() - _rule_miss.get(month, 0) < 600:
        return None
    _rule_miss[month] = time.time()  # cleared on success; stops every request retrying a failing pick
    path = f"pool/rule-{month}.json"
    try:
        got = await ledger._get(path)
    except Exception:  # noqa: BLE001
        return None
    if not got:
        try:
            await settle(now)
            live = await live_days()
        except Exception as e:  # noqa: BLE001
            logger.warning("pool settle/load failed: %s", e)
            return None
        days = {**seed().get("days", {}), **live}
        got = {**pick(days, month), "month": month, "live_days": sum(1 for d in live if d < month),
               "seed_days": sum(1 for d in seed().get("days", {}) if d < month),
               "picked_at": now.astimezone(ledger.IST).strftime("%Y-%m-%d %H:%M")}
        await ledger._put(path, got)
    _rule[month] = got
    _rule_miss.pop(month, None)
    return got


def as_rule(lr: dict) -> dict:
    """The learned grid rule in rules.json terms (SELL 1D)."""
    p = lr["rule"]
    return {"min_net": p["min_net"], "vix": p["vix"], "ngap": p["ngap"], "tr5_max": p["trend"],
            "top": min(p["k"], K_CAP)}


def _group(c: dict) -> str:
    if c.get("tradable"):
        return "traded"
    why = c.get("why") or "?"
    if why.startswith("ranked #"):
        return f"blocked: outside the top {K_CAP} by news velocity"
    return "blocked: " + why.split(" (")[0][:60]


async def summary(days: int = 120) -> dict:
    """What the pool has learned so far: taken vs blocked vs post-lock candidates, after costs."""
    global _summary
    if _summary and time.time() - _summary[0] < 120:
        return _summary[1]
    try:
        await settle()  # cheap when there is nothing to score (one listing)
    except Exception as e:  # noqa: BLE001
        logger.warning("pool settle failed: %s", e or type(e).__name__)
    live = await live_days()
    groups: dict[str, list[float]] = {}
    for d in sorted(live)[-days:]:
        for c in live[d]["cands"]:
            if c.get("r_oc") is None:
                continue
            groups.setdefault(_group(c), []).append(-c["r_oc"] - COST)
        for c in live[d].get("post", []):
            if c.get("r_rc") is not None:
                groups.setdefault("post-lock news", []).append(-c["r_rc"] - COST)
    stats = {g: {"n": len(v), "avg_pct": round(sum(v) / len(v) * 100, 3), "win": round(sum(x > 0 for x in v) / len(v), 2)}
             for g, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))}
    lr = await learned()
    day = datetime.now(ledger.IST).strftime("%Y-%m-%d")
    try:
        tr = await _load(day)
    except Exception:  # noqa: BLE001
        tr = None
    today = {"date": day, "candidates": len(tr["cands"]), "post_lock": len(tr.get("post", [])),
             "recorded_at": tr.get("recorded_at"), "rebuilt": tr.get("rebuilt")} if tr else None
    # the newest scored day, stock by stock, so a blocked winner (or loser) can be named
    scored = [d for d in sorted(live) if any(c.get("r_oc") is not None for c in live[d]["cands"])]
    latest = None
    if scored:
        d = scored[-1]
        row = lambda c, r: {"t": c["t"], "net": c.get("net"), "vel": c.get("vel"), "at": c.get("at"),  # noqa: E731
                            "pct": round((-r - COST) * 100, 3)}
        latest = {"date": d,
                  "cands": [{**row(c, c["r_oc"]), "group": _group(c), "why": c.get("why")}
                            for c in live[d]["cands"] if c.get("r_oc") is not None],
                  "post": [row(c, c["r_rc"]) for c in live[d].get("post", []) if c.get("r_rc") is not None]}
    out = {"live_days": len(live), "today": today, "latest": latest, "seed_days": len(seed().get("days", {})), "groups": stats, "rule": lr,
           "how": "Every SELL call FIOS makes is scored at the close, traded or not. On the first visit "
                  "of each month the SELL rule is re-picked on all scored days before that month."}
    _summary = (time.time(), out)
    return out
