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
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from app.signals import market
from app.signals.universe import STOCK_BY_TICKER

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
COST_PCT = 0.10
BLOB_API = os.getenv("VERCEL_BLOB_API_URL", "https://vercel.com/api/blob")
LOCAL_DIR = Path(os.getenv("FIOS_LEDGER_DIR", "/tmp/fios_ledger"))
_mem: dict[str, dict] = {}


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
                    "ref_price": t["price"], "drivers": t["drivers"][:2], "headline": (t.get("headlines") or [""])[0]})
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
    if existing and existing.get("trades") == rec["trades"]:
        return None  # nothing changed since the last pre-open write
    await _put(path, rec)
    _mem[day] = rec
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
    if nifty and nifty[0] and nifty[3]:
        res["vs_nifty_pct"] = round(side * ((c / o - 1) - (nifty[3] / nifty[0] - 1)) * 100 - COST_PCT, 3)
    sp, tp = (t.get("plan") or {}).get("stop_pct"), (t.get("plan") or {}).get("target_pct")
    if h and lo and sp and tp:
        adverse = (h / o - 1) * 100 if side < 0 else (1 - lo / o) * 100
        favour = (1 - lo / o) * 100 if side < 0 else (h / o - 1) * 100
        res["stop_touched"] = adverse >= sp
        res["target_touched"] = favour >= tp
    return res


async def history(days: int = 60) -> dict:
    paths = (await _list("ledger/"))[-days:]
    recs = []
    for p in paths:
        try:
            r = await _get(p)
            if r:
                recs.append(r)
        except Exception as e:  # noqa: BLE001
            logger.warning("ledger read %s failed: %s", p, e)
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

    if any(r["date"] == today for r in recs) and market_status().get("open"):
        todays = [syms[t["ticker"]] for r in recs if r["date"] == today for t in r["trades"] if t["ticker"] in syms]
        if todays:
            live_q = await market.quotes(todays, ttl=10)
    out_days, all_trades = [], []
    for r in recs:
        scored = []
        for t in r.get("trades", []):
            if t.get("horizon_days", 1) != 1:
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


async def selftest() -> dict:
    """Write and read back a small file to prove the store works."""
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        await _put("health/ping.json", {"at": stamp})
        back = await _get("health/ping.json")
        return {"ok": (back or {}).get("at") == stamp, "storage": storage()}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "storage": storage(), "error": str(e)[:200]}
