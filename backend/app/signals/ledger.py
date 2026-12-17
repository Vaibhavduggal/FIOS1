"""
Forward-test ledger: FIOS's real-world track record, kept automatically.

Every trading day the playbook's tradable calls are written down BEFORE the open. From 08:00 IST the
plan is provisional (it follows the news); at the first look from 08:45 (LOCK_AT) it is locked, and
that locked list is the day's trade list: the one to place in the 09:00-09:08 pre-open auction and the
one scored. If nobody looked between 08:45 and 09:15, the last provisional plan is locked; if there was
none, the first look between 09:15 and 10:30 is recorded and flagged "late". Each recorded trade is
then scored exactly like the backtest: enter at the open, exit at the close, after 0.10% costs,
outright and vs the Nifty. During the session the open trades show live P&L.

Storage: a private Vercel Blob store (BLOB_READ_WRITE_TOKEN), one JSON file per day under
ledger/. Without a token (local runs, tests) it falls back to files on disk.
"""

from __future__ import annotations

import json
import math
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from app.signals import market, tradingdays
from app.signals.universe import STOCK_BY_TICKER

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
COST_PCT = 0.14  # Indian intraday charges ~0.106% + ~0.03% slippage on the exit (entry in the pre-open auction)
# Vercel Blob on the free plan allows ~2,000 writes/lists and ~10,000 reads a month. Lists and reads are
# cached here and writes only happen when the plan's trade list actually changes (at most every 15 min).
LIST_TTL = 600
WRITE_GAP = 900
LOCK_AT = (8, 45)  # IST: the trade list is final from here (orders go in at 09:00-09:08)
BLOB_API = os.getenv("VERCEL_BLOB_API_URL", "https://vercel.com/api/blob")
# Without a Blob token every record is a plain file under the project folder (backend/data/store/ledger/...,
# pool/..., minutes/1m/...), the same paths the Blob store uses.
LOCAL_DIR = Path(os.getenv("FIOS_LEDGER_DIR") or Path(__file__).resolve().parents[2] / "data" / "store")
_mem: dict[str, dict] = {}
_list_cache: dict[str, tuple[float, list[str]]] = {}
_last_write: dict[str, float] = {}
_status_miss: dict[str, float] = {}


# ───────────────────────── storage ─────────────────────────

def _token() -> str | None:
    return os.getenv("BLOB_READ_WRITE_TOKEN") or None


def storage() -> str:
    return "vercel-blob" if _token() else "local-disk"


def _local(path: str) -> Path:
    return LOCAL_DIR.joinpath(*path.split("/"))


async def put_bytes(path: str, body: bytes, content_type: str = "application/json") -> None:
    tok = _token()
    if not tok:
        f = _local(path)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".part")
        tmp.write_bytes(body)
        tmp.replace(f)  # a crash mid-write never leaves half a record
        return
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.put(f"{BLOB_API}/", params={"pathname": path}, content=body, headers={
            "authorization": f"Bearer {tok}", "x-api-version": "13", "x-vercel-blob-access": "private",
            "x-add-random-suffix": "0", "x-allow-overwrite": "1", "x-content-type": content_type,
            "x-cache-control-max-age": "60"})
        r.raise_for_status()


async def get_bytes(path: str, tok: str | None = None) -> bytes | None:
    tok = tok or _token()
    if not tok:
        f = _local(path)
        return f.read_bytes() if f.exists() else None
    store = tok.split("_")[3] if tok.count("_") >= 3 else ""
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"https://{store}.private.blob.vercel-storage.com/{path}", params={"cache": "0"},
                        headers={"authorization": f"Bearer {tok}"})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.content


async def _put(path: str, data: dict) -> None:
    await put_bytes(path, json.dumps(data).encode())


async def _get(path: str) -> dict | None:
    body = await get_bytes(path)
    return json.loads(body) if body is not None else None


async def _list(prefix: str, tok: str | None = None) -> list[str]:
    tok = tok or _token()
    if not tok:
        if not LOCAL_DIR.exists():
            return []
        return sorted(p for p in (f.relative_to(LOCAL_DIR).as_posix() for f in LOCAL_DIR.rglob("*")
                                  if f.is_file() and not f.name.endswith(".part")) if p.startswith(prefix))
    out, cursor = [], None
    async with httpx.AsyncClient(timeout=20) as c:
        while True:
            params = {"prefix": prefix, "limit": "1000", **({"cursor": cursor} if cursor else {})}
            r = await c.get(f"{BLOB_API}/", params=params,
                            headers={"authorization": f"Bearer {tok}", "x-api-version": "13"})
            r.raise_for_status()
            j = r.json()
            out += [b["pathname"] for b in j.get("blobs", [])]
            if not j.get("hasMore"):
                return sorted(out)
            cursor = j.get("cursor")


# Past days never change, so they are kept in one bundle file per folder (ledger/_bundle.json,
# pool/_bundle.json): a fresh server instance reads 1 file instead of one per day (Blob's monthly
# operation allowance would otherwise run out as the record grows).
_bundles: dict[str, dict] = {}
_bundle_new: dict[str, int] = {}


def is_day_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.endswith(".json") and not name.startswith("_") and not name.startswith("rule-")


async def get_day(prefix: str, day: str, final=lambda rec: True) -> dict | None:
    """prefix/day.json, from the bundle when it is there. A final record read from its own file joins
    the bundle (written by flush_bundle)."""
    b = _bundles.get(prefix)
    if b is None:
        try:
            b = await _get(f"{prefix}_bundle.json") or {}
        except Exception as e:  # noqa: BLE001
            logger.warning("bundle read %s failed: %s", prefix, str(e) or type(e).__name__)
            b = {}
        _bundles[prefix] = b
    if day in b:
        return b[day]
    rec = await _get(f"{prefix}{day}.json")
    if rec and final(rec):
        b[day] = rec
        _bundle_new[prefix] = _bundle_new.get(prefix, 0) + 1
    return rec


async def flush_bundle(prefix: str) -> None:
    if not _bundle_new.get(prefix):
        return
    try:
        await _put(f"{prefix}_bundle.json", _bundles[prefix])
        _bundle_new[prefix] = 0
    except Exception as e:  # noqa: BLE001
        logger.warning("bundle write %s failed: %s", prefix, str(e) or type(e).__name__)


# ───────────────────────── recording ─────────────────────────

def session_window(now: datetime | None = None) -> str | None:
    """'preopen' (08:00-08:45 IST), 'final' (08:45-09:15), 'late' (09:15-15:30) on NSE trading days, else None."""
    t = (now or datetime.now(timezone.utc)).astimezone(IST)
    if not tradingdays.is_trading_day(t):
        return None
    hm = (t.hour, t.minute)
    if (8, 0) <= hm < LOCK_AT:
        return "preopen"
    if LOCK_AT <= hm < (9, 15):
        return "final"
    if (9, 15) <= hm < (15, 30):
        return "late"
    return None


def book_of(t: dict) -> str:
    """Which SELL 1D book a ledger trade belongs to (records before the split: the model's had a limit)."""
    return t.get("book") or ("learner" if t.get("model") == "learner" else "rule")


def _entry_from(pb: dict) -> list[dict]:
    """One ledger entry per order (a stock both books pick has two). A paper or skipped order is recorded
    with no quantity: it is scored (the kill switch counts it) but adds no rupees to the account."""
    out = []
    for t in pb.get("trades", []):
        side = -1 if "SELL" in t["action"] else 1
        base = {"ticker": t["ticker"], "name": t["name"], "action": t["action"], "side": side,
                "horizon_days": t["horizon_days"], "net": t["signal"]["net"],
                "rank": (t.get("rank") or {}).get("position"), "velocity": (t.get("features") or {}).get("velocity"),
                "plan": {k: t["plan"].get(k) for k in ("stop_pct", "target_pct")},
                "ref_price": t["price"], "drivers": t["drivers"][:2], "headline": (t.get("headlines") or [""])[0]}
        ords = t.get("orders") or ([t["order"]] if t.get("order") else [])
        if not ords:
            out.append({**base, "qty": None})
            continue
        for o in ords:
            e = {**base, "qty": o.get("qty") if not o.get("paper") else 0}
            if o.get("book"):
                e["book"] = o["book"]
            if o.get("paper"):
                e["paper"] = True
            if o.get("order_type") == "LIMIT":
                e["model"] = "learner"
                if not o.get("any_open"):
                    e["limit_price"] = o["limit_price"]
            out.append(e)
    return out


def _orders_from(pb: dict) -> list[dict]:
    return [{k: o.get(k) for k in ("ticker", "side", "qty", "price", "value", "stop_price", "max_loss_rs", "skip",
                                    "order_type", "limit_price", "book", "paper")
             if o.get(k) is not None} for o in (pb.get("capital_plan") or {}).get("orders", [])]


def lock_time(now: datetime | None = None) -> datetime:
    t = (now or datetime.now(timezone.utc)).astimezone(IST)
    return t.replace(hour=LOCK_AT[0], minute=LOCK_AT[1], second=0, microsecond=0)


async def needs_rebuild(now: datetime | None = None) -> bool:
    """After the open with nothing recorded today: the day's list must be rebuilt as of 08:45."""
    now = now or datetime.now(timezone.utc)
    if session_window(now) != "late":
        return False
    day = now.astimezone(IST).strftime("%Y-%m-%d")
    if day in _mem:
        return False
    try:
        rec = await _get(f"ledger/{day}.json")
    except Exception:  # noqa: BLE001
        return False
    if rec:
        _mem[day] = rec
    return not rec


async def locked_today(now: datetime | None = None) -> bool:
    """Is today's list already locked (by this instance or another)?"""
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(IST).strftime("%Y-%m-%d")
    rec = _mem.get(day)
    if rec is None or not rec.get("locked"):
        try:
            rec = await _get(f"ledger/{day}.json")
        except Exception:  # noqa: BLE001
            return False
        if rec:
            _mem[day] = rec
    return bool(rec and rec.get("locked"))


async def maybe_record(pb: dict, now: datetime | None = None, rebuilt: bool = False) -> dict | None:
    """Write today's plan if we are in the recording window. Returns the record written, if any."""
    now = now or datetime.now(timezone.utc)
    win = session_window(now)
    if not win:
        return None
    day = now.astimezone(IST).strftime("%Y-%m-%d")
    path = f"ledger/{day}.json"
    existing = _mem.get(day)
    if existing is not None and not existing.get("locked") and win != "preopen":
        existing = None  # about to lock: another server instance may already have locked it, so re-read
    if existing is None:
        try:
            existing = await _get(path)
        except Exception as e:  # noqa: BLE001
            logger.warning("ledger read failed: %s", str(e) or type(e).__name__)
            return None
    if existing and existing.get("locked"):
        _mem[day] = existing
        return None
    stamp = now.astimezone(IST).strftime("%H:%M")
    if existing and win == "late":
        rec = {**existing, "locked": True, "locked_at": stamp}  # nobody looked 08:45-09:15: lock the last plan
    else:
        locked = win in ("final", "late")
        when = "rebuilt" if rebuilt else win
        rec = {"date": day, "recorded_at": stamp, "when": when, "locked": locked,
               "trades": _entry_from(pb), "orders": _orders_from(pb),
               "watch": [w["ticker"] for w in pb.get("watch", [])[:10]]}
        fp = pb.get("fear_paper") or {}
        if fp.get("active"):  # paper only: the high-VIX BUY 5D basket (playbook.fear_paper)
            rec["fear_buys"] = fp.get("picks", [])
            rec["fear_vix_pct"] = fp.get("vix_pct")
        if locked:
            rec["locked_at"] = stamp
        if rebuilt:
            rec["locked_at"] = f"{LOCK_AT[0]:02d}:{LOCK_AT[1]:02d} (rebuilt at {stamp})"
        elif win == "late":  # first plan of the day came after the open: it can only be traded from now
            for t in rec["trades"]:
                t["entry_at"] = "record"
        if existing and not locked:
            same = {(t["ticker"], t["action"]) for t in existing.get("trades", [])} == \
                   {(t["ticker"], t["action"]) for t in rec["trades"]}
            if same:
                return None  # same trades (prices and scores drift; the plan didn't change)
            if now.timestamp() - _last_write.get(day, 0) < WRITE_GAP:
                return None  # changed, but we wrote recently: pick it up on a later look
    await _put(path, rec)
    _mem[day] = rec
    _last_write[day] = now.timestamp()
    _list_cache.clear()
    return rec


async def plan_status(now: datetime | None = None) -> dict:
    """Is the next session's trade list still provisional, or locked (final)?"""
    now = now or datetime.now(timezone.utc)
    t = now.astimezone(IST)
    session = market.session_cutoff(now)
    out = {"state": "provisional", "session": session, "locks_at": f"{LOCK_AT[0]:02d}:{LOCK_AT[1]:02d} IST"}
    if session != t.strftime("%Y-%m-%d"):
        return out
    rec = _mem.get(session)
    if (rec is None or not rec.get("locked")) and (t.hour, t.minute) >= LOCK_AT \
            and time.time() - _status_miss.get(session, 0) > LIST_TTL:
        try:
            rec = await _get(f"ledger/{session}.json") or rec
        except Exception:  # noqa: BLE001
            pass
        if rec and rec.get("locked"):
            _mem[session] = rec
        else:
            _status_miss[session] = time.time()
    if rec and rec.get("locked"):
        out.update(state="final", locked_at=rec.get("locked_at") or rec.get("recorded_at"),
                   when=rec.get("when"), orders=rec.get("orders") or [],
                   trades=[{k: x.get(k) for k in ("ticker", "action", "qty", "ref_price", "plan")} for x in rec.get("trades", [])])
    return out


# ───────────────────────── scoring ─────────────────────────

EXIT_1515, STOP_SLIP = 0.00047, 0.001  # as the backtest (scripts/bt_live_replay.py): close-to-15:15 drift, stop fill slip


def score_trade(t: dict, bar: list[float] | None, nifty: list[float] | None, live: dict | None = None,
                mins: dict | None = None) -> dict:
    """Score one order as if it was really placed. bar = [open, high, low, close] for the day (or None);
    live = intraday quote while the day is open; mins = the stock's saved minute bars for the day
    ({"exit": price at 15:15, "high", "low" up to 15:15}, minutes.exits).

    Same fills as the backtest (scripts/bt_live_split.py): entry at the open (the pre-open auction); a SELL
    limit fills only if the open is at or above it; the SL-M stop, if the price reached it before 15:15, fills
    0.1% beyond the stop; otherwise the trade is bought back at 15:15 (the real 15:15 price when the minute
    bars are saved, else the close moved by the backtest's average close-to-15:15 drift); NSE charges in
    rupees on the order's value (playbook.charges). An order with qty 0 (too dear for the account, or
    paper) is scored the same way but marked not placed: it adds no rupees."""
    from app.signals import playbook

    side = t["side"]
    o = h = lo = c = None
    if bar:
        o, h, lo, c = bar
    if live and live.get("day_open"):
        o = o or live["day_open"]
        c = live.get("price")
        h, lo = live.get("day_high") or h, live.get("day_low") or lo
    if t.get("entry_at") == "record" and t.get("ref_price"):
        o = t["ref_price"]  # late plan: scored from the price when it was recorded, not the open
    if not o or not c:
        return {**t, "status": "pending"}
    lim = t.get("limit_price")
    if lim and side < 0 and o < lim - 1e-9:
        # SELL LIMIT in the pre-open auction: the stock opened below the limit, so the order never filled
        return {**t, "entry": None, "open": round(o, 2), "status": "not_filled",
                "why": f"opened at ₹{o:,.2f}, below the ₹{lim:,.2f} limit: no trade"}
    exit_how = "now" if live else "close"
    if not live and mins and mins.get("exit"):
        c, h, lo, exit_how = mins["exit"], mins.get("high") or h, mins.get("low") or lo, "15:15"
    elif not live:
        c, exit_how = c - side * EXIT_1515 * o, "close-est"  # no minute bars: the backtest's estimate
    sp = (t.get("plan") or {}).get("stop_pct")
    stopped = False
    if sp and t.get("entry_at") != "record":
        # the SL-M order sits sp% beyond the fill (the open): if the price reached it, the trade ended there
        worst = h if side < 0 else lo
        if worst and side * (worst / o - 1) * 100 <= -sp:
            stopped, c, exit_how = True, o * (1 - side * sp / 100) * (1 - side * STOP_SLIP), "stop"
    qty = t.get("qty")
    q = qty or 1
    cost_rs = playbook.charges(q * o)
    pnl = (side * (c - o) * q - cost_rs) / (q * o) * 100
    res = {**t, "entry": round(o, 2), "exit": round(c, 2), "exit_how": exit_how, "pnl_pct": round(pnl, 3),
           "win": pnl > 0, "status": "live" if live else "closed", "stopped": stopped,
           "placed": bool(qty), "cost_pct": round(cost_rs / (q * o) * 100, 3)}
    if qty:
        res["pnl_rs"] = round(side * (c - o) * qty - cost_rs, 1)
        res["charges_rs"] = round(cost_rs, 1)
    elif qty == 0:
        res["why"] = "not placed (paper: too dear for the account's order size); scored for the record, no rupees"
    if nifty and nifty[0] and nifty[3]:
        res["vs_nifty_pct"] = round(side * ((c / o - 1) - (nifty[3] / nifty[0] - 1)) * 100 - res["cost_pct"], 3)
    tp = (t.get("plan") or {}).get("target_pct")
    if h and lo and sp and tp:
        adverse = (h / o - 1) * 100 if side < 0 else (1 - lo / o) * 100
        favour = (1 - lo / o) * 100 if side < 0 else (h / o - 1) * 100
        res["stop_touched"] = adverse >= sp
        res["target_touched"] = favour >= tp
    return res


async def _records(days: int) -> list[dict]:
    """Ledger records, oldest first. The listing is cached for LIST_TTL; a past day's record never
    changes so it is read once per instance; today's is re-read with the listing."""
    today = datetime.now(IST).strftime("%Y-%m-%d")
    hit = _list_cache.get("ledger/")
    if hit and time.time() - hit[0] < LIST_TTL:
        paths = hit[1]
        fresh_today = False
    else:
        paths = await _list("ledger/")
        _list_cache["ledger/"] = (time.time(), paths)
        fresh_today = True
    recs = []
    for p in [x for x in paths if is_day_file(x)][-days:]:
        day = p.rsplit("/", 1)[-1].removesuffix(".json")
        r = _mem.get(day)
        if r is None or (day == today and fresh_today and day not in _last_write):
            try:
                r = await _get(p) if day >= today else await get_day("ledger/", day)
            except Exception as e:  # noqa: BLE001
                logger.warning("ledger read %s failed: %s", p, str(e) or type(e).__name__)
                r = None
            if r:
                _mem[day] = r
        if r:
            recs.append(r)
    await flush_bundle("ledger/")
    return recs


async def history(days: int = 60) -> dict:
    recs = await _records(days)
    today = datetime.now(IST).strftime("%Y-%m-%d")
    tickers = sorted({t["ticker"] for r in recs for t in r.get("trades", [])})
    syms = {tk: STOCK_BY_TICKER[tk].yahoo for tk in tickers if tk in STOCK_BY_TICKER}
    # enough daily bars to cover the oldest record (Yahoo's 3mo range is ~62 sessions; older trades would
    # turn "pending" and silently drop out of the equity that sizes the orders)
    oldest = min((r["date"] for r in recs), default=today)
    age = (datetime.fromisoformat(today) - datetime.fromisoformat(oldest)).days
    rng = "3mo" if age < 80 else "1y" if age < 350 else "2y"
    bars = {}
    for tk, sym in syms.items():
        try:
            bars[tk] = await market.daily_ohlc(sym, rng)
        except Exception:  # noqa: BLE001
            bars[tk] = {}
    nifty = await market.daily_ohlc("^NSEI", rng)
    live_q = {}
    from app.signals.runner import market_status

    live_nifty = None
    if any(r["date"] == today for r in recs) and market_status().get("open"):
        try:
            ctx = await market.context()
            if ctx.get("nifty_gap") is not None:
                live_nifty = {"gap": ctx["nifty_gap"]}
        except Exception:  # noqa: BLE001
            pass
        todays = [syms[t["ticker"]] for r in recs if r["date"] == today for t in r["trades"] if t["ticker"] in syms]
        if todays:
            live_q = await market.quotes(todays, ttl=10)
    out_days, all_trades = [], []
    from app.signals import rules
    lim = (((rules.config().get("calls") or {}).get("SELL 1D") or {}).get("rule") or {}).get("ngap")
    nd = sorted(nifty)
    from app.signals import minutes

    for r in recs:
        scored = []
        mins = {}
        if r["date"] < today or not market_status().get("open"):
            try:
                mins = await minutes.exits(r["date"])
            except Exception:  # noqa: BLE001
                mins = {}
        gap = None
        if r["date"] < today:
            # the Nifty gap the evening scoring froze (pool.settle): Yahoo's daily bars can lose or revise a day
            # later, and a skip shown live must stay a skip in the record
            try:
                from app.signals import pool
                gap = ((await pool._load(r["date"])) or {}).get("ngap")
            except Exception:  # noqa: BLE001
                gap = None
        if gap is None and r["date"] in nifty and nd.index(r["date"]) > 0:
            gap = nifty[r["date"]][0] / nifty[nd[nd.index(r["date"]) - 1]][3] - 1
        if gap is None and r["date"] == today:
            gap = (live_nifty or {}).get("gap")
        for t in r.get("trades", []):
            if t.get("horizon_days", 1) != 1:
                continue
            if r.get("when") == "late":
                t = {**t, "entry_at": "record"}  # records written before entry_at existed
            live = live_q.get(syms.get(t["ticker"], "")) if r["date"] == today else None
            m = None if live else mins.get(syms.get(t["ticker"], ""))
            bar = None if live else bars.get(t["ticker"], {}).get(r["date"])
            if bar is None and m and m.get("open"):  # Yahoo dropped the day's bar: FIOS's own minute bars have it
                bar = [m["open"], m["high"], m["low"], m.get("close") or m["exit"]]
            args = (bar, nifty.get(r["date"]), live, m)
            if lim is not None and gap is None and t["side"] < 0 and t.get("model") != "learner" and r["date"] < today:
                scored.append({**t, "status": "unscored", "why": "Nifty's opening jump that day is unknown, so whether "
                               "the skip rule applied can't be checked: left out of the totals"})
                continue
            if lim is not None and gap is not None and t["side"] < 0 and gap > lim and t.get("model") != "learner":
                scored.append({**t, "status": "skipped", "if_placed": if_placed(t, *args),
                               "why": f"Nifty opened {gap * 100:+.2f}% (rule: skip shorts above +{lim * 100:.1f}%)"})
                continue
            s = score_trade(t, *args)
            if s.get("status") == "not_filled":
                s["if_placed"] = if_placed(t, *args)
            scored.append(s)
            if s.get("status") == "closed":
                all_trades.append(s)
        out_days.append({**{k: r[k] for k in ("date", "recorded_at", "when")}, "trades": scored,
                         "day_pnl_pct": round(sum(s["pnl_pct"] for s in scored if "pnl_pct" in s) / max(1, len([s for s in scored if "pnl_pct" in s])), 3)
                         if any("pnl_pct" in s for s in scored) else None})
    n = len(all_trades)
    summary = {"days": len([d for d in out_days if d["trades"]]), "trades": n, "storage": storage()}
    if n:
        summary["pnl_rs"] = round(sum(t.get("pnl_rs") or 0 for t in all_trades), 1)
        summary.update({"hit": round(sum(t["win"] for t in all_trades) / n, 3),
                        "avg_pct": round(sum(t["pnl_pct"] for t in all_trades) / n, 3),
                        "sum_pct": round(sum(t["pnl_pct"] for t in all_trades), 2),
                        "preopen_only_hit": None})
        pre = [t for d, r in zip(out_days, recs) if r.get("when") == "preopen" for t in d["trades"] if t.get("status") == "closed"]
        if pre:
            summary["preopen_only_hit"] = round(sum(t["win"] for t in pre) / len(pre), 3)
        last20 = all_trades[-20:]
        summary["last20_wins"] = sum(t["win"] for t in last20)
        summary["kill_switch"] = len(last20) >= 20 and summary["last20_wins"] < 9
        kill = {}
        for b in ("rule", "learner"):  # each book has its own switch (as tested: scripts/bt_live_split.py)
            lb = [t for t in all_trades if t.get("horizon_days", 1) == 1 and t["side"] < 0 and book_of(t) == b][-20:]
            w = sum(t["win"] for t in lb)
            kill[b] = {"trades": len(lb), "wins": w, "on": len(lb) >= 20 and w < 9}
        summary["kill"] = kill
        summary["check"] = forward_check(all_trades, [s for d in out_days for s in d["trades"]], kill)
    sig = signal_check(out_days)
    if sig:
        summary["signal"] = sig
    return {"days": list(reversed(out_days)), "summary": summary}


def if_placed(t: dict, *args) -> dict | None:
    """What an order FIOS kept out of the market (the rule book's Nifty-gap skip, or a learner limit the open
    never reached) would have made as a plain sell at the open, scored exactly like a placed order. Kept
    beside the order, never in the strategy's P&L: the backtest skipped those orders too, so the paper
    account must as well, but this shows whether FIOS's pick itself was right and whether the filter helped."""
    s = score_trade({**t, "limit_price": None}, *args)
    if "pnl_pct" not in s:
        return None
    return {k: s[k] for k in ("entry", "exit", "exit_how", "pnl_pct", "win", "stopped", "status", "pnl_rs") if k in s}


def signal_check(days: list[dict]) -> dict | None:
    """Were FIOS's picks right, whatever happened to the orders? Every SELL 1D pick (one per stock a day,
    a stock both books chose counts once) scored as a sell at the open bought back at 15:15, after charges:
    placed orders as scored, skipped or unfilled ones by what they would have made (if_placed). kept_out =
    the orders the skip or the limit kept out: a positive average there means the filter cost money."""
    picks, out = {}, []
    for d in days:
        for t in d["trades"]:
            if t.get("horizon_days", 1) != 1 or t["side"] >= 0:
                continue
            kept = t.get("status") in ("skipped", "not_filled")
            s = t.get("if_placed") if kept else t
            if not s or s.get("status") != "closed":
                continue
            if kept:
                out.append(s)
            picks.setdefault((d["date"], t["ticker"]), s)  # a filled limit also filled at the open: same score
    if not picks:
        return None

    def stats(xs: list[dict]) -> dict:
        n = len(xs)
        return {"orders": n, "right": round(sum(x["win"] for x in xs) / n, 3) if n else None,
                "avg_pct": round(sum(x["pnl_pct"] for x in xs) / n, 3) if n else None}
    p = list(picks.values())
    return {**stats(p), "kept_out": {**stats(out), "pnl_rs": round(sum(x.get("pnl_rs") or 0 for x in out), 1)}}


EXPECT_PATH = Path(__file__).resolve().parents[2] / "reports" / "forward_expect.json"
CHECK_MIN = 20


def forward_check(closed: list[dict], every: list[dict], kill: dict | None = None) -> dict:
    """Is the paper account doing what the backtest said it would? Per SELL 1D book: the average result
    per order after charges and the win rate, against the backtest's (reports/forward_expect.json, from
    scripts/bt_forward_expect.py). z = how many standard errors the live average is from the backtest's.
    "on track" means not worse than the backtest so far, which is not proof of profit: one order's result
    swings ~1.9%, so proving a +0.1% edge by itself takes years of orders; the backtest is the main
    evidence and this check is there to catch FIOS breaking."""
    try:
        exp = json.loads(EXPECT_PATH.read_text())["books"]
    except Exception:  # noqa: BLE001
        exp = {}
    out = {}
    for b in ("rule", "learner"):
        mine = [t for t in closed if t.get("horizon_days", 1) == 1 and t["side"] < 0 and book_of(t) == b]
        tries = [t for t in every if t.get("horizon_days", 1) == 1 and t["side"] < 0 and book_of(t) == b
                 and t.get("status") in ("closed", "not_filled")]
        e = exp.get(b) or {}
        n = len(mine)
        r = {"trades": n, "placed": sum(1 for t in mine if t.get("placed")),
             "pnl_rs": round(sum(t.get("pnl_rs") or 0 for t in mine), 1), "expect": e}
        if n:
            avg = sum(t["pnl_pct"] for t in mine) / n
            r.update(avg_pct=round(avg, 3), win=round(sum(t["win"] for t in mine) / n, 3))
            if tries:
                r["fill_rate"] = round(n / len(tries), 3)
            if e.get("sd_pct"):
                r["z"] = round((avg - e["avg_pct"]) / (e["sd_pct"] / math.sqrt(n)), 2)
                if e["avg_pct"] > 0:
                    r["trades_to_prove"] = math.ceil((2 * e["sd_pct"] / e["avg_pct"]) ** 2)
        z = r.get("z")
        if (kill or {}).get(b, {}).get("on"):
            v, say = "stop", "kill switch on (fewer than 9 wins in the last 20): stop placing this book's orders"
        elif n < CHECK_MIN or z is None:
            v, say = "early", f"too early: {n} of {CHECK_MIN} scored orders needed before comparing with the backtest"
        elif z <= -2:
            v, say = "review", "well below the backtest (more than bad luck explains): something changed, review before trading on"
        elif z <= -1:
            v, say = "watch", "below the backtest, but still inside normal luck: keep going, watch it"
        else:
            v, say = "on_track", "on track: in line with the backtest so far (not proof of profit yet)"
        r.update(verdict=v, say=say)
        out[b] = r
    return out


# ───────────────────────── fear-day paper test ─────────────────────────

FEAR_HOLD = 5  # sessions, entry day included: buy at the day's open, sell at the 5th session's close
FEAR_CAPITAL = 15000.0


def score_basket(rec: dict, bars: dict[str, dict], sessions: list[str]) -> dict:
    """One fear day's paper basket, scored like scripts/bt_fear_buys.py: equal rupees per stock, entry at
    the open of the record day (the recorded price for a late record), exit at the close of the 5th session,
    exact delivery charges. Until the 5th close it is marked to the latest close ("open")."""
    from app.signals.playbook import delivery_charges
    picks = rec.get("fear_buys") or []
    d = rec["date"]
    out = {"date": d, "picks": [], "status": "pending"}
    if not picks:
        out["status"] = "none"
        return out
    after = [x for x in sessions if x >= d]
    exit_day = after[FEAR_HOLD - 1] if len(after) >= FEAR_HOLD else None
    out["exit_day"] = exit_day
    per = FEAR_CAPITAL / len(picks)
    rets, done = [], True
    for p in picks:
        b = bars.get(p["ticker"], {})
        o = (b.get(d) or [None])[0]
        if rec.get("when") == "late" and p.get("ref_price"):
            o = p["ref_price"]
        if exit_day:  # sold at the 5th close (or the last close before it, if the stock did not trade that day)
            last = max((x for x in b if d <= x <= exit_day), default=None)
        else:  # still held: marked to the latest close
            last = max((x for x in b if x >= d), default=None)
        if not o or not last:
            out["picks"].append({**p, "status": "pending"})
            done = False
            continue
        c = b[last][3]
        if not exit_day:
            done = False
        r = c / o - 1 - delivery_charges(per) / per
        rets.append(r)
        out["picks"].append({**p, "entry": round(o, 2), "exit": round(c, 2), "net_pct": round(r * 100, 2), "to": last})
    if rets:
        out["net_pct"] = round(sum(rets) / len(rets) * 100, 3)
        out["status"] = "closed" if done and len(rets) == len(picks) else "open"
        out["pnl_rs"] = round(FEAR_CAPITAL * sum(rets) / len(rets))
    return out


async def fear_history(days: int = 250) -> dict:
    """The fear-day paper test: every high-VIX day's BUY 5D basket, scored, plus the record as you would
    have traded it (₹15k, a new basket only after the previous one is sold)."""
    from app.signals.playbook import FEAR_BACKTEST
    recs = [r for r in await _records(days) if r.get("fear_buys") is not None]
    today = datetime.now(IST).strftime("%Y-%m-%d")
    tickers = sorted({p["ticker"] for r in recs for p in r.get("fear_buys", [])})
    oldest = min((r["date"] for r in recs), default=today)
    age = (datetime.fromisoformat(today) - datetime.fromisoformat(oldest)).days
    rng = "3mo" if age < 80 else "1y" if age < 350 else "2y"
    bars = {}
    for tk in tickers:
        if tk in STOCK_BY_TICKER:
            try:
                bars[tk] = await market.daily_ohlc(STOCK_BY_TICKER[tk].yahoo, rng)
            except Exception:  # noqa: BLE001
                bars[tk] = {}
    sessions = sorted(await market.daily_ohlc("^NSEI", rng))
    if today not in sessions and tradingdays.is_trading_day(datetime.now(IST)):
        sessions.append(today)
    baskets = [score_basket(r, bars, sessions) for r in recs]
    closed = [b for b in baskets if b["status"] == "closed"]
    traded, free_from = [], ""
    for b in baskets:  # as traded with one pot of money: skip baskets bought while the last is still held
        if b["status"] in ("closed", "open") and b["date"] > free_from:
            traded.append(b)
            free_from = b.get("exit_day") or "9999"
    summ = {"fear_days": len(recs), "baskets": len([b for b in baskets if b["status"] != "none"]), "closed": len(closed),
            "backtest": FEAR_BACKTEST, "paper_only": True}
    if closed:
        summ["avg_net_pct"] = round(sum(b["net_pct"] for b in closed) / len(closed), 3)
        summ["win_rate"] = round(sum(b["net_pct"] > 0 for b in closed) / len(closed), 3)
    if traded:
        summ["as_traded_rs"] = sum(b.get("pnl_rs") or 0 for b in traded)
        summ["as_traded_baskets"] = len(traded)
    return {"baskets": list(reversed(baskets)), "summary": summ}


_equity_cache: tuple[float, dict] | None = None


async def equity(start: float | None = None) -> dict:
    """The account grows with its results: starting capital (FIOS_CAPITAL, default ₹15,000) plus the
    rupee P&L of every closed trade in the ledger. Cached 10 minutes."""
    global _equity_cache
    start = float(start if start is not None else os.getenv("FIOS_CAPITAL", "15000"))
    if _equity_cache and time.time() - _equity_cache[0] < 600 and _equity_cache[1]["start"] == start:
        return _equity_cache[1]
    since = os.getenv("FIOS_CAPITAL_SINCE", "")  # FIOS_CAPITAL was the real balance on this date: count P&L after it
    pnl = month_pnl = 0.0
    kill = None
    month = datetime.now(IST).strftime("%Y-%m")
    try:
        h = await history(250)
        for d in h["days"]:
            if d["date"] <= since:
                continue
            p = sum(t.get("pnl_rs") or 0 for t in d["trades"] if t.get("status") == "closed")
            pnl += p
            if d["date"][:7] == month:
                month_pnl += p
        kill = (h.get("summary") or {}).get("kill")
    except Exception as e:  # noqa: BLE001
        logger.warning("equity: ledger unavailable (%s); using starting capital", str(e) or type(e).__name__)
    m_start = start + pnl - month_pnl
    out = {"start": start, "realised_pnl": round(pnl, 1), "equity": round(max(start + pnl, 0.0), 1),
           "month": month, "month_pnl": round(month_pnl, 1),
           "month_pct": round(month_pnl / m_start * 100, 2) if m_start > 0 else None, "kill": kill}
    if since:
        out["since"] = since
    _equity_cache = (time.time(), out)
    return out


async def selftest() -> dict:
    """Write and read back a small file to prove the store works."""
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        await _put("health/ping.json", {"at": stamp})
        back = await _get("health/ping.json")
        return {"ok": (back or {}).get("at") == stamp, "storage": storage()}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "storage": storage(), "error": str(e)[:200]}
