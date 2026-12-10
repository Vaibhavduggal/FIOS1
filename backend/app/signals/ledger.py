"""
Forward-test ledger: FIOS's real-world track record, kept automatically.

Every trading day the playbook's tradable calls are written down BEFORE the open (08:00-09:15 IST;
the latest pre-open plan wins). If nothing was recorded pre-open, the first look between 09:15
and 10:30 is recorded and flagged "late". After that the day is locked. Each recorded trade is
then scored exactly like the backtest: enter at the open, exit at the close, after 0.10% costs,
outright and vs the Nifty. During the session the open trades show live P&L.

Storage: a private Vercel Blob store (BLOB_READ_WRITE_TOKEN), one JSON file per day under
ledger/. Without a token (local runs, tests) it falls back to files on disk.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from app.signals import market
from app.signals.universe import STOCK_BY_TICKER

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
COST_PCT = 0.14  # Indian intraday charges ~0.106% + ~0.03% slippage on the exit (entry in the pre-open auction)
# Vercel Blob on the free plan allows ~2,000 writes/lists and ~10,000 reads a month. Lists and reads are
# cached here and writes only happen when the plan's trade list actually changes (at most every 15 min).
LIST_TTL = 600
WRITE_GAP = 900
BLOB_API = os.getenv("VERCEL_BLOB_API_URL", "https://vercel.com/api/blob")
LOCAL_DIR = Path(os.getenv("FIOS_LEDGER_DIR", "/tmp/fios_ledger"))
_mem: dict[str, dict] = {}
_list_cache: dict[str, tuple[float, list[str]]] = {}
_last_write: dict[str, float] = {}


# ───────────────────────── storage ─────────────────────────

def _token() -> str | None:
    return os.getenv("BLOB_READ_WRITE_TOKEN") or None


def storage() -> str:
    return "vercel-blob" if _token() else "local-disk"


async def _put(path: str, data: dict) -> None:
    body = json.dumps(data).encode()
    tok = _token()
    if not tok:
        LOCAL_DIR.mkdir(parents=True, exist_ok=True)
        (LOCAL_DIR / path.replace("/", "_")).write_bytes(body)
        return
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.put(f"{BLOB_API}/", params={"pathname": path}, content=body, headers={
            "authorization": f"Bearer {tok}", "x-api-version": "13", "x-vercel-blob-access": "private",
            "x-add-random-suffix": "0", "x-allow-overwrite": "1", "x-content-type": "application/json",
            "x-cache-control-max-age": "60"})
        r.raise_for_status()


async def _get(path: str) -> dict | None:
    tok = _token()
    if not tok:
        f = LOCAL_DIR / path.replace("/", "_")
        return json.loads(f.read_text()) if f.exists() else None
    store = tok.split("_")[3] if tok.count("_") >= 3 else ""
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"https://{store}.private.blob.vercel-storage.com/{path}", params={"cache": "0"},
                        headers={"authorization": f"Bearer {tok}"})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()


async def _list(prefix: str) -> list[str]:
    tok = _token()
    if not tok:
        if not LOCAL_DIR.exists():
            return []
        p = prefix.replace("/", "_")
        return sorted(f.name.replace("_", "/", 1) for f in LOCAL_DIR.iterdir() if f.name.startswith(p))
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


# ───────────────────────── recording ─────────────────────────

def session_window(now: datetime | None = None) -> str | None:
    """'preopen' (08:00-09:15 IST), 'late' (09:15-10:30) on weekdays, else None."""
    t = (now or datetime.now(timezone.utc)).astimezone(IST)
    if t.weekday() >= 5:
        return None
    hm = (t.hour, t.minute)
    if (8, 0) <= hm < (9, 15):
        return "preopen"
    if (9, 15) <= hm < (10, 30):
        return "late"
    return None


def _entry_from(pb: dict) -> list[dict]:
    out = []
    for t in pb.get("trades", []):
        side = -1 if "SELL" in t["action"] else 1
        out.append({"ticker": t["ticker"], "name": t["name"], "action": t["action"], "side": side,
                    "horizon_days": t["horizon_days"], "net": t["signal"]["net"],
                    "rank": (t.get("rank") or {}).get("position"), "velocity": (t.get("features") or {}).get("velocity"),
                    "plan": {k: t["plan"].get(k) for k in ("stop_pct", "target_pct")},
                    "ref_price": t["price"], "drivers": t["drivers"][:2], "headline": (t.get("headlines") or [""])[0],
                    "qty": (t.get("order") or {}).get("qty")})
    return out


async def maybe_record(pb: dict, now: datetime | None = None) -> dict | None:
    """Write today's plan if we are in the recording window. Returns the record written, if any."""
    now = now or datetime.now(timezone.utc)
    win = session_window(now)
    if not win:
        return None
    day = now.astimezone(IST).strftime("%Y-%m-%d")
    path = f"ledger/{day}.json"
    existing = _mem.get(day)
    if existing is None:
        try:
            existing = await _get(path)
        except Exception as e:  # noqa: BLE001
            logger.warning("ledger read failed: %s", e)
            return None
    if existing and (existing.get("locked") or win == "late"):
        _mem[day] = existing
        return None
    rec = {"date": day, "recorded_at": now.astimezone(IST).strftime("%H:%M"), "when": win,
           "locked": win == "late", "trades": _entry_from(pb),
           "watch": [w["ticker"] for w in pb.get("watch", [])[:10]]}
    if existing:
        same = {(t["ticker"], t["action"]) for t in existing.get("trades", [])} == \
               {(t["ticker"], t["action"]) for t in rec["trades"]}
        if same:
            return None  # same trades (prices and scores drift; the plan didn't change)
        if now.timestamp() - _last_write.get(day, 0) < WRITE_GAP and win == "preopen":
            return None  # changed, but we wrote recently: pick it up on a later look
    await _put(path, rec)
    _mem[day] = rec
    _last_write[day] = now.timestamp()
    _list_cache.clear()
    return rec


# ───────────────────────── scoring ─────────────────────────

def score_trade(t: dict, bar: list[float] | None, nifty: list[float] | None, live: dict | None = None) -> dict:
    """bar = [open, high, low, close] for the day (or None). live = intraday quote if the day is open."""
    side = t["side"]
    o = h = lo = c = None
    if bar:
        o, h, lo, c = bar
    if live and live.get("day_open"):
        o = o or live["day_open"]
        c = live.get("price")
        h, lo = live.get("day_high") or h, live.get("day_low") or lo
    if not o or not c:
        return {**t, "status": "pending"}
    pnl = side * (c / o - 1) * 100 - COST_PCT
    res = {**t, "entry": round(o, 2), "exit": round(c, 2), "pnl_pct": round(pnl, 3), "win": pnl > 0,
           "status": "live" if live else "closed"}
    if t.get("qty"):
        res["pnl_rs"] = round(t["qty"] * o * pnl / 100, 1)
    if nifty and nifty[0] and nifty[3]:
        res["vs_nifty_pct"] = round(side * ((c / o - 1) - (nifty[3] / nifty[0] - 1)) * 100 - COST_PCT, 3)
    sp, tp = (t.get("plan") or {}).get("stop_pct"), (t.get("plan") or {}).get("target_pct")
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
    for p in paths[-days:]:
        day = p.rsplit("/", 1)[-1].removesuffix(".json")
        r = _mem.get(day)
        if r is None or (day == today and fresh_today and day not in _last_write):
            try:
                r = await _get(p)
            except Exception as e:  # noqa: BLE001
                logger.warning("ledger read %s failed: %s", p, e)
                r = None
            if r:
                _mem[day] = r
        if r:
            recs.append(r)
    return recs


async def history(days: int = 60) -> dict:
    recs = await _records(days)
    today = datetime.now(IST).strftime("%Y-%m-%d")
    tickers = sorted({t["ticker"] for r in recs for t in r.get("trades", [])})
    syms = {tk: STOCK_BY_TICKER[tk].yahoo for tk in tickers if tk in STOCK_BY_TICKER}
    bars = {}
    for tk, sym in syms.items():
        try:
            bars[tk] = await market.daily_ohlc(sym)
        except Exception:  # noqa: BLE001
            bars[tk] = {}
    nifty = await market.daily_ohlc("^NSEI")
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
    for r in recs:
        scored = []
        gap = None
        if r["date"] in nifty and nd.index(r["date"]) > 0:
            gap = nifty[r["date"]][0] / nifty[nd[nd.index(r["date"]) - 1]][3] - 1
        if gap is None and r["date"] == today:
            gap = (live_nifty or {}).get("gap")
        for t in r.get("trades", []):
            if t.get("horizon_days", 1) != 1:
                continue
            if lim is not None and gap is not None and t["side"] < 0 and gap > lim:
                scored.append({**t, "status": "skipped", "why": f"Nifty opened {gap * 100:+.2f}% (rule: skip shorts above +{lim * 100:.1f}%)"})
                continue
            live = live_q.get(syms.get(t["ticker"], "")) if r["date"] == today else None
            bar = None if live else bars.get(t["ticker"], {}).get(r["date"])
            s = score_trade(t, bar, nifty.get(r["date"]), live)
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
    return {"days": list(reversed(out_days)), "summary": summary}


_equity_cache: tuple[float, dict] | None = None


async def equity(start: float | None = None) -> dict:
    """The account grows with its results: starting capital (FIOS_CAPITAL, default ₹15,000) plus the
    rupee P&L of every closed trade in the ledger. Cached 10 minutes."""
    global _equity_cache
    start = float(start if start is not None else os.getenv("FIOS_CAPITAL", "15000"))
    if _equity_cache and time.time() - _equity_cache[0] < 600 and _equity_cache[1]["start"] == start:
        return _equity_cache[1]
    pnl = 0.0
    try:
        pnl = (await history(250))["summary"].get("pnl_rs") or 0.0
    except Exception as e:  # noqa: BLE001
        logger.warning("equity: ledger unavailable (%s); using starting capital", e)
    out = {"start": start, "realised_pnl": round(pnl, 1), "equity": round(max(start + pnl, 0.0), 1)}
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
