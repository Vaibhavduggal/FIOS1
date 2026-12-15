from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.signals import intel, ledger, market, minutes, montecarlo, outlook, physical, playbook, pool, rules
from app.signals.drivers import DRIVER_BY_ID, DRIVERS
from app.signals.engine import build_events, expand_signals, simulate
from app.signals.geo import locate
from app.signals.runner import get_runner
from app.signals.sources import Item
from app.signals.universe import INDICES, MACRO, STOCK_BY_TICKER, STOCKS

router = APIRouter(prefix="/signals", tags=["signals"])
logger = logging.getLogger(__name__)


@router.get("/wire")
async def wire():
    """Newest headlines, the publisher feeds re-checked at most every 15 s. New market-moving headlines
    go into the signal engine and trigger an early indicator rebuild."""
    return await get_runner().wire()


@router.get("/snapshot")
async def snapshot():
    """Everything the live dashboard needs, refreshed in the background."""
    r = get_runner()
    if os.getenv("SIGNALS_SERVERLESS"):
        return await r.ensure_fresh(float(os.getenv("SIGNALS_STALE_SEC", "60")))
    return r.snapshot


@router.get("/status")
async def status():
    """Small health/status view (refreshes in serverless mode like /snapshot)."""
    snap = await snapshot()
    return {"generated_at": snap.get("generated_at"), "market": snap.get("market"), "counts": snap.get("counts"),
            "sources": snap.get("sources"), "top_events": [e["label"] for e in snap.get("events", [])[:8]]}


_ideas_cache: dict[tuple, dict] = {}


async def _live_snapshot() -> dict:
    r = get_runner()
    if os.getenv("SIGNALS_SERVERLESS"):
        return await r.ensure_fresh(float(os.getenv("SIGNALS_STALE_SEC", "60")))
    return r.snapshot


@router.get("/ideas")
async def ideas(horizon: int = 5, limit: int = 25):
    """Buy / sell / hold calls: live signals -> Monte Carlo odds, range and trade plan per stock."""
    snap = await _live_snapshot()
    horizon = max(1, min(horizon, 60))
    key = (snap.get("generated_at"), horizon, limit)
    if key not in _ideas_cache:
        rows = await montecarlo.ideas(snap.get("board", []), horizon, limit, seed_key=str(snap.get("generated_at")))
        _ideas_cache.clear()
        _ideas_cache[key] = {"generated_at": snap.get("generated_at"), "horizon_days": horizon,
                             "market": snap.get("market"), "ideas": rows}
    return _ideas_cache[key]


async def _record(pb: dict) -> dict | None:
    """Forward test: write down the day's plan. If nobody looked before the open, the list is rebuilt
    from the news as it stood at 08:45, so the record (and a late trader) get the real pre-open list."""
    from app.signals.runner import plan_snapshot

    built: dict = {}

    async def rebuild() -> dict:
        if "pb" not in built:
            built["pb"] = await playbook.build(await plan_snapshot(get_runner(), ledger.lock_time()), 30)
        return built["pb"]

    rec = None
    partial = False
    try:  # about to lock: the list must see the whole last 24h of news, as in the backtest
        if ledger.session_window() in ("final", "late") and not await ledger.locked_today():
            partial = await get_runner().complete_gdelt() > 0
    except Exception as e:  # noqa: BLE001
        logger.warning("GDELT top-up before the lock: %s", str(e) or type(e).__name__)
    try:
        if partial or await ledger.needs_rebuild():
            rec = await ledger.maybe_record(await rebuild(), rebuilt=True)
        else:
            rec = await ledger.maybe_record(pb)
    except Exception as e:  # noqa: BLE001
        logger.warning("ledger record failed: %s", str(e) or type(e).__name__)
    try:  # the candidate pool: every SELL call of the day, traded or not, for the monthly re-pick
        await pool.observe(pb, rebuild)
    except Exception as e:  # noqa: BLE001
        logger.warning("pool observe failed: %s", str(e) or type(e).__name__)
    return rec


@router.get("/playbook")
async def playbook_route(limit: int = 30):
    """Tradable calls (rules from the year-long backtest) + the most affected stocks.
    When the market is closed this is the plan for the next session."""
    snap = await _live_snapshot()
    pb = await playbook.build(snap, max(5, min(limit, 60)))
    await _record(pb)
    try:
        st = await ledger.plan_status()
        pb = {**pb, "plan_status": st, "decision": playbook.today_decision(pb, st)}
    except Exception as e:  # noqa: BLE001
        logger.warning("plan status failed: %s", str(e) or type(e).__name__)
    return pb


@router.get("/ledger")
async def ledger_route(days: int = 60):
    """FIOS's real-world record: each day's pre-open trades, scored open->close like the backtest."""
    return await ledger.history(max(1, min(days, 250)))


@router.get("/ledger/fear")
async def ledger_fear_route(days: int = 250):
    """Paper test (no orders): FIOS's BUY 5D calls on high-VIX days, held 5 sessions, delivery charges."""
    return await ledger.fear_history(max(1, min(days, 250)))


@router.get("/ledger/selftest")
async def ledger_selftest_route():
    return await ledger.selftest()


@router.get("/ledger/record")
async def ledger_record_route():
    """Called by the daily cron before the open (and safe to call any time)."""
    snap = await _live_snapshot()
    pb = await playbook.build(snap, 30)
    rec = await _record(pb)
    settled = None
    try:
        settled = await pool.settle()
    except Exception as e:  # noqa: BLE001
        logger.warning("pool settle failed: %s", str(e) or type(e).__name__)
    return {"window": ledger.session_window(), "recorded": rec, "storage": ledger.storage(), "pool_settled": settled}


@router.get("/minutes/collect")
async def minutes_collect_route(interval: str = "1m", rng: str = ""):
    """Daily cron after the close: save finished sessions' minute bars (Yahoo keeps 1m only ~7 days).
    interval 1m (rng 5d|8d) or 5m (rng 5d|60d); days already saved are skipped."""
    try:
        return await minutes.collect(interval, rng or None)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/minutes/status")
async def minutes_status_route():
    return await minutes.status()


@router.get("/learning")
async def learning_route():
    """What FIOS has learned: every SELL call scored at the close (traded, blocked, post-lock news)
    and this month's re-picked rule."""
    return await pool.summary()


_live_cache: dict = {}


@router.get("/live")
async def live_route(tickers: str = ""):
    """Fast price feed for the dashboard (cached ~10 s): requested tickers, the current board,
    indices and commodities. Does not rebuild signals, so it is cheap to poll."""
    snap = get_runner().snapshot or {}
    want = [t for t in tickers.split(",") if t in STOCK_BY_TICKER][:40]
    want += [b["ticker"] for b in snap.get("board", [])[:20] if b["ticker"] not in want]
    syms = {t: STOCK_BY_TICKER[t].yahoo for t in want}
    syms.update({i.symbol: i.yahoo for i in INDICES})
    syms.update({k: v[0] for k, v in MACRO.items()})
    key = ",".join(sorted(syms))
    hit = _live_cache.get(key)
    if hit and time.time() - hit[0] < 10:
        return hit[1]
    q = await market.quotes(list(syms.values()), ttl=10)
    from app.signals.runner import market_status

    out = {"ts": datetime.now(timezone.utc).isoformat(), "market": market_status(),
           "prices": {k: {f: q[s].get(f) for f in ("price", "change_pct", "day_open", "day_high", "day_low", "time")}
                      for k, s in syms.items() if s in q},
           "signals_at": snap.get("generated_at")}
    _live_cache.clear()
    _live_cache[key] = (time.time(), out)
    return out


@router.get("/physical")
async def physical_route():
    """Satellite and physical-world readings: tanker transits through key chokepoints (IMF PortWatch,
    from satellite AIS), thermal anomalies at refineries and Gulf terminals (NASA FIRMS VIIRS),
    disasters (GDACS) and weather (Open-Meteo), next to the market prices they bear on."""
    data = await physical.fetch_all()
    snap = get_runner().snapshot or {}
    prices = {m["id"]: m for m in snap.get("macro", [])}
    if not prices:  # cold instance: fetch the commodity quotes directly
        try:
            q = await market.quotes([sym for sym, _ in MACRO.values()])
            prices = {k: {"id": k, "label": lbl, **q[sym]} for k, (sym, lbl) in MACRO.items() if sym in q}
        except Exception:  # noqa: BLE001
            prices = {}
    return {"layers": data.get("layers", {}), "status": data.get("status", {}),
            "alerts": [{"title": i.title, "hits": (i.extra or {}).get("hits"), "published": i.published.isoformat()}
                       for i in data.get("items", [])],
            "prices": prices,
            "note": "Satellites measure physical supply (ships, fires, floods, heat). Prices come from markets; "
                    "these readings tell you which way supply pressure is pushing them. Not yet backtested, "
                    "so physical-only signals are shown but never marked tradable."}


@router.get("/company-news")
async def company_news_route():
    """India company news for the covered stocks: results, earnings calls, orders, deals, ratings,
    management and regulatory news. For reading only: none of it reaches the engine or the playbook."""
    from app.signals import filings

    return await filings.company_news()


@router.get("/outlook")
async def outlook_route():
    """Commodity outlook (gold, crude, silver, gas, copper) for the next week and month: news pressure,
    momentum, dollar/yields and satellite oil flows, read together by Jev, plus the stocks each moves."""
    snap = await _live_snapshot()
    out = await outlook.build(snap)
    try:  # each commodity's live record and the self-correcting challenger (display only)
        from app.signals import commodlearn
        return await asyncio.wait_for(commodlearn.view(out), timeout=15)
    except Exception as e:  # noqa: BLE001
        logger.warning("commodity check unavailable: %s", str(e) or type(e).__name__)
        return out


@router.get("/health")
async def health_route():
    """Problems that cost trades (no weekday wake on the Mac, on battery, today's list locked late)."""
    from app.signals import health
    return await health.check()


@router.get("/reaction")
async def reaction_route():
    """How every FIOS stock, theme and sector moved today next to what FIOS read in the news, and the gap-up fade
    paper idea (shown, never traded)."""
    from app.signals import reaction

    return await reaction.view()


@router.get("/outlook/check")
async def outlook_check_route():
    """Was FIOS right about gold, crude, silver, gas and copper? Every evening's forecast, scored after 5 and
    20 trading days, why each miss happened (which inputs pointed the wrong way), how often each input has
    been right, and the self-correcting challenger's record."""
    from app.signals import commodlearn
    return await commodlearn.report()


@router.get("/intel")
async def intel_route():
    """Prediction markets, earthquakes, military flights, CFTC positioning, and direct news feed health."""
    data = await intel.fetch_all()
    feeds = (get_runner().snapshot or {}).get("feeds")
    if not feeds:
        from app.signals import sources

        _, feeds = await sources.fetch_direct_feeds()
    return {"layers": data.get("layers", {}), "status": data.get("status", {}), "feeds": feeds,
            "alerts": [{"title": i.title, "hits": (i.extra or {}).get("hits")} for i in data.get("items", [])]}


@router.get("/rules")
async def rules_route():
    return rules.config()


@router.get("/track-record")
async def track_record():
    """Walk-forward backtest of FIOS calls on real NSE prices (see scripts/backtest_gdelt.py)."""
    return montecarlo.track_record()


@router.get("/montecarlo/{ticker}")
async def montecarlo_one(ticker: str, horizon: int = 5, paths: int = 5000):
    """Full Monte Carlo for one stock or index: fan chart, return histogram, sample paths, plan."""
    snap = await _live_snapshot()
    t = ticker.upper()
    sig = next((b for b in snap.get("board", []) if b["ticker"] == t), None)
    if sig is None:
        ix = next((i for i in snap.get("indices", []) if i.get("symbol") == t), None)
        if ix and ix.get("net"):
            sig = {"net": ix["net"], "bias": ix.get("bias"), "confidence": 0.6, "price": ix.get("price"), "is_index": True}
    res = await montecarlo.run(t, sig, horizon, paths, seed_key=str(snap.get("generated_at")), detail=True)
    if res is None:
        raise HTTPException(404, "unknown ticker or no price history")
    return res


@router.post("/refresh")
async def refresh(x_ingest_token: str | None = Header(default=None)):
    token = os.getenv("INGEST_TOKEN")
    if token and x_ingest_token != token:
        raise HTTPException(401, "invalid token")
    snap = await get_runner().cycle(force=True)
    return {"generated_at": snap["generated_at"], "counts": snap.get("counts"), "sources": snap.get("sources")}


@router.get("/events/{event_id}")
async def event(event_id: str):
    for e in get_runner().snapshot.get("events", []):
        if e["id"] == event_id:
            return e
    raise HTTPException(404, "event not live")


@router.get("/stock/{ticker}")
async def stock(ticker: str):
    t = ticker.upper()
    st = STOCK_BY_TICKER.get(t)
    if not st:
        raise HTTPException(404, "unknown ticker")
    r = get_runner()
    snap = r.snapshot
    events = []
    for e in snap.get("events", []):
        for s in e["signals"]:
            if s["ticker"] == t:
                events.append({"event_id": e["id"], "label": e["label"], "title": e["title"], **s})
    board = next((b for b in snap.get("board", []) if b["ticker"] == t), None)
    q = await market.quotes([st.yahoo])
    betas = {k.split("|")[1]: v for k, v in r.betas.items() if k.startswith(st.yahoo + "|") and v.get("n")}
    return {"ticker": t, "name": st.name, "sector": st.sector, "tags": st.tags, "quote": q.get(st.yahoo),
            "view": board, "events": events, "betas": betas}


@router.get("/drivers")
async def drivers():
    return [{"id": d.id, "name": d.name, "category": d.category, "proxy": d.proxy,
             "proxy_label": MACRO[d.proxy][1] if d.proxy else None,
             "up_label": d.up_label, "down_label": d.down_label, "event_like": d.event_like,
             "impacts": [{"target": i.target, "sign": i.sign, "weight": i.weight, "why": i.why} for i in d.impacts],
             "chains": [{"driver": c[0], "sign": c[1], "weight": c[2]} for c in d.chains]} for d in DRIVERS]


@router.get("/universe")
async def universe():
    return {"stocks": [{"ticker": s.ticker, "name": s.name, "sector": s.sector, "tags": s.tags} for s in STOCKS],
            "indices": [{"symbol": i.symbol, "name": i.name} for i in INDICES]}


@router.get("/simulate")
async def simulate_route(driver: str, move: float = 5.0, compute_betas: bool = True):
    """What-if: e.g. driver=crude_oil&move=5 -> Brent +5%. Event drivers: move=+1 / -1."""
    d = DRIVER_BY_ID.get(driver)
    if not d:
        raise HTTPException(404, "unknown driver")
    r = get_runner()
    if compute_betas and d.proxy:
        proxy_sym = MACRO[d.proxy][0]
        res = simulate(driver, move, r.betas)
        missing = [STOCK_BY_TICKER[s["ticker"]].yahoo for s in res["signals"]
                   if f"{STOCK_BY_TICKER[s['ticker']].yahoo}|{proxy_sym}" not in r.betas][:20]
        for sy in missing:
            b = await market.compute_beta(sy, proxy_sym)
            if b:
                r.betas[f"{sy}|{proxy_sym}"] = {**b, "_ts": datetime.now(timezone.utc).timestamp()}
        if missing:
            r.store.set("betas", r.betas)
    return simulate(driver, move, r.betas)


class AnalyzeIn(BaseModel):
    text: str = Field(..., min_length=10, max_length=5000)
    source: str = "manual"


@router.post("/analyze")
async def analyze(body: AnalyzeIn):
    """Paste any headline, tweet or statement -> instant signal read."""
    geo = locate(body.text)
    item = Item(source=body.source, title=body.text[:300], text=body.text, url="",
                published=datetime.now(timezone.utc), credibility=0.7, india=True,
                lat=geo[0] if geo else None, lng=geo[1] if geo else None, country=geo[2] if geo else "")
    events = build_events([item])
    r = get_runner()
    for e in events:
        expand_signals(e, r.betas, r.macro_quotes)
    return {"events": [e.to_dict() for e in events],
            "note": None if events else "No known market driver or listed company detected in this text."}
