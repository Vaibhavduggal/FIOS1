"""
Background loop: polls each source on its own cadence, recomputes signals and
keeps a dashboard snapshot in memory.

  Google News RSS  every SIGNALS_NEWS_MIN   (default 3 min)
  GDELT 15-min     checked every 5 min, processed when a new slot appears
  X                every SIGNALS_X_MIN      (default 10 min, only with X_BEARER_TOKEN)
  Quotes           every 2 min
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from app.signals import intel, jev, llm, market, outlook, physical, sources, tradingdays
from app.signals.drivers import DRIVER_BY_ID, DRIVERS
from app.signals.engine import build_events, detect, expand_signals, stock_board
from app.signals.store import Store
from app.signals.universe import INDICES, MACRO, STOCK_BY_TICKER

logger = logging.getLogger("fios.signals.runner")


def limit(serverless_s: float, local_s: float) -> float:
    """Time limit for one step of a sweep. On Vercel every request had to finish within 60 s, so each step got a
    few seconds and caught up over several sweeps. On your computer or a server nothing waits on a sweep (pages
    read the last snapshot), so each step gets the time it needs: all key headlines judged by Jev in one sweep,
    the whole night of GDELT on the first, every beta and quote."""
    return serverless_s if os.getenv("SIGNALS_SERVERLESS") == "1" else local_s
logging.getLogger("httpx").setLevel(logging.WARNING)

IST = timezone(timedelta(hours=5, minutes=30))


def market_status(now: datetime | None = None) -> dict:
    t = (now or datetime.now(timezone.utc)).astimezone(IST)
    mins = t.hour * 60 + t.minute
    trading = tradingdays.is_trading_day(t)
    open_ = trading and 9 * 60 + 15 <= mins <= 15 * 60 + 30
    pre = trading and 9 * 60 <= mins < 9 * 60 + 15
    out = {"ist": t.strftime("%a %d %b %H:%M IST"), "open": open_, "pre_open": pre,
           "label": "OPEN" if open_ else "PRE-OPEN" if pre else "CLOSED"}
    hol = tradingdays.holiday(t) if t.weekday() < 5 else None
    if hol:
        out.update(holiday=hol, label="HOLIDAY")
    return out


class SignalRunner:
    def __init__(self, store: Store | None = None):
        self.store = store or Store()
        self.snapshot: dict = {"generated_at": None, "events": [], "board": [], "status": "starting"}
        self.headlines: deque[dict] = deque(maxlen=600)
        self.status: dict[str, dict] = {
            "gdelt": {"ok": None, "last": None, "detail": "waiting", "every": "15 min"},
            "news": {"ok": None, "last": None, "detail": "waiting", "every": f"feeds 1 min, Google News {self._news_min()} min"},
            "x": {"ok": None, "last": None, "detail": "set X_BEARER_TOKEN to enable" if not sources.x_enabled() else "waiting",
                  "every": f"{self._x_min()} min"},
            "market": {"ok": None, "last": None, "detail": "waiting", "every": "2 min"},
            "ai_briefs": {"ok": llm.enabled(), "last": None,
                          "detail": "free model via OpenRouter/Groq" if llm.enabled() else "set OPENROUTER_API_KEY (free) to enable"},
            "jev": {"ok": jev.enabled() or None, "last": None, "every": "on refresh",
                    "detail": "Jev headline checks" if jev.enabled() else "set TYPESAFE_API_KEY to enable"},
            "intel": {"ok": None, "last": None, "every": "15 min",
                      "detail": "Polymarket odds, USGS quakes, military flights (adsb.lol), CFTC positioning"},
            "satellite": {"ok": None, "last": None, "every": "30 min",
                          "detail": "NASA FIRMS fires, IMF PortWatch ship counts, GDACS disasters, Open-Meteo weather"},
        }
        self.physical: dict = {"layers": {}, "status": {}}
        self.outlook: dict = {}
        self.feed_status: dict = {}
        self.intel: dict = {"layers": {}, "status": {}}
        self._next: dict[str, float] = {}
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._refresh: asyncio.Future | None = None
        self._backfill_task: asyncio.Task | None = None  # GDELT catch-up in the background (always-on mode)
        self._wire_at = 0.0
        self._wire_task: asyncio.Future | None = None
        self._seen: dict[str, str] = {}  # headline url -> when FIOS first saw it
        self._dirty = False  # market-relevant news arrived since the last indicator rebuild
        self.betas: dict = self.store.get("betas", {}) or {}
        self.macro_quotes: dict = {}
        self.index_quotes: dict = {}
        self.stock_quotes: dict = {}
        self.briefs: dict = self.store.get("briefs", {}) or {}
        self.reactions: dict = {}

    @staticmethod
    def _news_min() -> float:
        return float(os.getenv("SIGNALS_NEWS_MIN", "3"))

    @staticmethod
    def _x_min() -> float:
        return float(os.getenv("SIGNALS_X_MIN", "10"))

    # ── lifecycle ──
    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())
            logger.info("Signal runner started")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(1)
        while True:
            try:
                await self.cycle()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.error("signal cycle failed: %s", e, exc_info=True)
            await asyncio.sleep(30)

    def _due(self, name: str, every_min: float) -> bool:
        now = time.time()
        if now >= self._next.get(name, 0):
            self._next[name] = now + every_min * 60
            return True
        return False

    def age_seconds(self) -> float | None:
        ts = self.snapshot.get("generated_at")
        if not ts:
            return None
        try:
            return (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds()
        except ValueError:
            return None

    async def ensure_fresh(self, max_age: float) -> dict:
        """Serverless mode: no background loop, so refresh on request when stale.

        Single-flight: one refresh at a time, shared by every request that arrives meanwhile (the
        dashboard asks for several endpoints at once; each used to start its own full refresh, which
        hammered Google News into 429s and pushed requests past Vercel's 60 s limit). A request that
        already has a snapshot waits a few seconds for the refresh, then gets the previous snapshot."""
        age = self.age_seconds()
        if age is not None and age < max_age and not (self._dirty and age > float(os.getenv("SIGNALS_NEWS_REBUILD_SEC", "15"))):
            return self.snapshot  # fresh enough, unless market-moving news arrived since the last rebuild
        t = self._refresh
        if t is None or t.done():
            t = self._refresh = asyncio.ensure_future(self.cycle())
        try:
            if age is None:
                await asyncio.shield(t)
            else:
                await asyncio.wait_for(asyncio.shield(t), timeout=float(os.getenv("SIGNALS_WAIT_SEC", "8")))
        except asyncio.TimeoutError:
            pass  # serve the previous snapshot; the refresh keeps going
        except Exception as e:  # noqa: BLE001
            logger.error("refresh failed: %s", e, exc_info=True)
        return self.snapshot

    # ── one cycle ──
    async def cycle(self, force: bool = False) -> dict:
        """Everything independent runs at once, each with a hard time limit, so a cold refresh stays
        well under the 60 s serverless limit (ingest ~25 s, then ~15 s of scoring)."""
        async with self._lock:
            self._dirty = False
            phys_task = asyncio.create_task(asyncio.wait_for(
                physical.fetch_all(), timeout=float(os.environ.get("SIGNALS_PHYSICAL_SEC", limit(22, 45)))))
            intel_task = asyncio.create_task(asyncio.wait_for(intel.fetch_all(), timeout=limit(18, 40)))
            tasks = []
            google = force or self._due("news", self._news_min())
            if google or self._due("feeds", float(os.getenv("SIGNALS_FEEDS_MIN", "1"))):
                tasks.append(self._poll_news(google))  # publisher feeds every minute, Google News every 3
            if force or self._due("gdelt", 5):
                tasks.append(self._poll_gdelt())
            if sources.x_enabled() and (force or self._due("x", self._x_min())):
                tasks.append(self._poll_x())
            if force or self._due("market", 2):
                tasks.append(asyncio.wait_for(self._poll_market(), timeout=limit(12, 25)))
            if tasks:
                try:
                    await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True),
                                           timeout=float(os.getenv("SIGNALS_INGEST_SEC", limit(26, 45))))
                except asyncio.TimeoutError:
                    logger.warning("ingest hit its time limit; scoring with what arrived")
            if self._due("prune", 360):
                self.store.prune()
            await self._recompute(phys_task, intel_task)
            return self.snapshot

    def _ingest(self, items: list[sources.Item], source: str) -> tuple[int, int]:
        matched = []
        for it in items:
            hits = detect(it)
            if it.source == "news":
                self.headlines.appendleft({
                    "title": it.title, "url": it.url, "publisher": it.publisher, "published": it.published.isoformat(),
                    "source": it.source, "drivers": sorted({h.driver for h in hits}), "credibility": it.credibility,
                    "lat": it.lat, "lng": it.lng,
                })
            if hits:
                matched.append(it)
                if it.source != "news":
                    self.headlines.appendleft({
                        "title": it.title, "url": it.url, "publisher": it.publisher or it.domain,
                        "published": it.published.isoformat(), "source": it.source,
                        "drivers": sorted({h.driver for h in hits}), "credibility": it.credibility,
                        "lat": it.lat, "lng": it.lng,
                    })
        stored = self.store.add_items(matched) if matched else 0
        return len(matched), stored

    async def wire(self, every: float | None = None) -> dict:
        """Fast news path for the dashboard: the publisher feeds at most every `every` seconds (default
        15). New headlines go straight into the signal engine, and a market-relevant one marks the
        indicators for a rebuild on the next snapshot request (instead of waiting out the 60 s)."""
        every = every if every is not None else float(os.getenv("SIGNALS_WIRE_SEC", "15"))
        if time.time() - self._wire_at >= every:
            if self._wire_task is None or self._wire_task.done():
                self._wire_task = asyncio.ensure_future(self._poll_wire())
            try:
                await asyncio.wait_for(asyncio.shield(self._wire_task), timeout=10)
            except Exception:  # noqa: BLE001  (timeout or feed error: serve what we have)
                pass
        heads = sorted({h["url"]: h for h in self.headlines}.values(), key=lambda h: h["published"], reverse=True)
        return {"fetched_at": datetime.fromtimestamp(self._wire_at, timezone.utc).isoformat() if self._wire_at else None,
                "signals_at": self.snapshot.get("generated_at"), "pending_rebuild": self._dirty,
                "items": [{**h, "seen_at": self._seen.get(h["url"])} for h in heads[:80]]}

    async def _poll_wire(self) -> None:
        items, feed_status = await sources.fetch_direct_feeds()
        self._wire_at = time.time()
        self.feed_status = feed_status
        known = {h["url"] for h in self.headlines}
        fresh = [i for i in items if i.url not in known]
        stamp = datetime.now(timezone.utc).isoformat()
        for i in fresh:
            self._seen.setdefault(i.url, stamp)
        if fresh:
            m, _ = self._ingest(fresh, "news")
            if m:
                self._dirty = True
        if len(self._seen) > 3000:
            for k in list(self._seen)[:1000]:
                del self._seen[k]

    def _mark(self, name: str, ok: bool, detail: str) -> None:
        self.status[name].update(ok=ok, detail=detail, last=datetime.now(timezone.utc).isoformat())

    async def _poll_news(self, google: bool = True) -> None:
        try:
            window = "1h" if self.store.get("news_backfilled") else "12h"

            async def none() -> list:
                return []
            (items, (direct, feed_status)) = await asyncio.gather(
                sources.fetch_google_news(window=window) if google else none(), sources.fetch_direct_feeds())
            items = items + direct
            self.feed_status = feed_status
            if google:
                self.store.set("news_backfilled", True)
            # de-dupe the headline buffer on re-poll
            known = {h["url"] for h in self.headlines}
            fresh = [i for i in items if i.url not in known]
            stamp = datetime.now(timezone.utc).isoformat()
            for i in fresh:
                self._seen.setdefault(i.url, stamp)
            m, s = self._ingest(fresh, "news")
            # a feed counts as live only if it delivered something from the last 12 h (Moneycontrol's RSS
            # answered "200 OK" for months while frozen in 2024)
            live_feeds = sum(1 for v in feed_status.values() if isinstance(v, int) and v > 0)
            quiet = [k for k, v in feed_status.items() if not (isinstance(v, int) and v > 0)]
            self._mark("news", True, f"{len(items)} headlines ({live_feeds}/{len(feed_status)} direct feeds"
                                     + (f"; silent: {', '.join(quiet)}" if quiet else "") + f"), "
                                     f"{len(fresh)} new, {m} market-relevant")
        except Exception as e:  # noqa: BLE001
            self._mark("news", False, str(e)[:200])

    async def _poll_gdelt(self) -> None:
        try:
            last_slot = self.store.get("gdelt_slot")
            async with sources._client() as c:
                urls = await sources.gdelt_latest_urls(c)
                slot = urls.get("gkg", "").rsplit("/", 1)[-1][:14]
                if slot and slot == last_slot:
                    self._mark("gdelt", True, f"up to date (slot {slot}, next in <15 min)")
                    await self._start_backfill()
                    return
                backfill = 0 if last_slot else int(os.getenv("SIGNALS_GDELT_BACKFILL", "4"))
                got_slot, items, conflicts = await sources.fetch_gdelt(c, slots_back=backfill)
            m, s = self._ingest(items, "gdelt")
            self.store.add_conflicts(conflicts[:400])
            self.store.set("gdelt_slot", slot)
            loaded = set(self.store.get("gdelt_loaded", []) or [])
            loaded.update(sources.slot_range(got_slot, backfill + 1))
            self.store.set("gdelt_loaded", sorted(loaded)[-120:])
            self._mark("gdelt", True, f"slot {got_slot}: {len(items)} articles scanned, {m} market-relevant, "
                                      f"{len(conflicts)} conflict events")
        except Exception as e:  # noqa: BLE001
            self._mark("gdelt", False, str(e)[:200])
        await self._start_backfill()

    async def _start_backfill(self) -> None:
        """Serverless: fill GDELT gaps inside this refresh. Always-on: in the background, so the refresh
        (and the news, prices and signals it shows) never waits for a long catch-up."""
        async def run():
            try:
                if await self._backfill_gdelt():
                    self._dirty = True
            except Exception as e:  # noqa: BLE001
                logger.warning("GDELT backfill failed: %s", str(e) or type(e).__name__)
        if os.getenv("SIGNALS_SERVERLESS") == "1":
            await run()
        elif self._backfill_task is None or self._backfill_task.done():
            self._backfill_task = asyncio.create_task(run())

    async def _backfill_gdelt(self, budget_s: float | None = None) -> int:
        """Fill in the whole last 24h of GDELT 15-min files (the window the engine and backtest use),
        a time-boxed chunk per refresh, so a fresh serverless instance catches up within a few requests.
        Returns the number of 15-min files added (0 when the 24h were already complete)."""
        budget_s = budget_s or float(os.getenv("SIGNALS_GDELT_BACKFILL_SEC", limit(20, 120)))
        newest = self.store.get("gdelt_slot")
        if not newest:
            return 0
        want = sources.slot_range(newest, 96)
        loaded = set(self.store.get("gdelt_loaded", []) or [])
        missing = [s for s in want if s not in loaded]
        if not missing:
            return 0
        t0 = time.time()
        sem = asyncio.Semaphore(8)
        got = 0
        async with sources._client() as c:
            async def one(stamp):
                if time.time() - t0 > budget_s:
                    return stamp, None
                async with sem:
                    try:
                        return stamp, await sources.fetch_gkg_slot(c, stamp)
                    except Exception:  # noqa: BLE001
                        return stamp, None
            for i in range(0, len(missing), 16):
                if time.time() - t0 > budget_s:
                    break
                for stamp, items in await asyncio.gather(*[one(s) for s in missing[i:i + 16]]):
                    if items is not None:
                        self._ingest(items, "gdelt")
                        loaded.add(stamp)
                        got += 1
        self.store.set("gdelt_loaded", sorted(loaded)[-120:])
        cover = len([s for s in want if s in loaded])
        self.status["gdelt"]["coverage"] = f"{cover}/96 slots of the last 24h"
        return got

    async def complete_gdelt(self, budget_s: float = 60.0) -> int:
        """Before the day's list locks: finish the 24h GDELT backfill (a cold instance has ~85/96 files after its
        first refresh; the rest takes a few seconds). Returns the files added; > 0 means the live board was built
        on part of the day's news."""
        if not self.store.get("gdelt_slot"):
            await self._poll_gdelt()
        return await self._backfill_gdelt(budget_s=budget_s)

    async def _poll_x(self) -> None:
        try:
            since = self.store.get("x_since_id")
            items, newest = await sources.fetch_x(since)
            if newest:
                self.store.set("x_since_id", newest)
            m, s = self._ingest(items, "x")
            self._mark("x", True, f"{len(items)} posts, {m} market-relevant")
        except Exception as e:  # noqa: BLE001
            self._mark("x", False, str(e)[:200])

    async def _poll_market(self) -> None:
        try:
            syms = [v[0] for v in MACRO.values()] + [i.yahoo for i in INDICES]
            board_syms = [STOCK_BY_TICKER[b["ticker"]].yahoo for b in self.snapshot.get("board", [])[:30]]
            q = await market.quotes(syms + board_syms)
            self.macro_quotes = {k: q[v[0]] for k, v in MACRO.items() if v[0] in q}
            self.index_quotes = {i.symbol: q[i.yahoo] for i in INDICES if i.yahoo in q}
            tradingdays.check_live((q.get("^NSEI") or {}).get("time"))
            self.stock_quotes.update({s.removesuffix(".NS"): q[s] for s in board_syms if s in q})
            self._mark("market", bool(q), f"{sum(1 for x in syms if x in q)}/{len(syms)} index & macro quotes")
        except Exception as e:  # noqa: BLE001
            self._mark("market", False, str(e)[:200])

    async def _update_betas(self, events, budget: int = 16) -> None:
        """Compute stock-vs-proxy betas for pairs that appear in live signals (cached 24h)."""
        todo = []
        now = time.time()
        for ev in events[:25]:
            if ev.driver.startswith("company:"):
                continue
            drivers = [DRIVER_BY_ID[ev.driver]] + [DRIVER_BY_ID[c[0]] for c in DRIVER_BY_ID[ev.driver].chains]
            proxies = {MACRO[d.proxy][0] for d in drivers if d.proxy}
            for s in ev.signals[:20]:
                st = STOCK_BY_TICKER[s["ticker"]]
                for p in proxies:
                    k = f"{st.yahoo}|{p}"
                    b = self.betas.get(k)
                    if not b or now - b.get("_ts", 0) > 86400:
                        todo.append((k, st.yahoo, p))
        seen = set()
        todo = [t for t in todo if not (t[0] in seen or seen.add(t[0]))][:budget]
        sem = asyncio.Semaphore(6)

        async def one(k, sy, p):
            async with sem:
                try:
                    b = await market.compute_beta(sy, p)
                except Exception:  # noqa: BLE001
                    b = None
            self.betas[k] = {**(b or {}), "_ts": now} if b else {"_ts": now, "beta": 0, "t": 0, "corr": 0, "n": 0}
        await asyncio.gather(*[one(*t) for t in todo])
        if todo:
            self.store.set("betas", self.betas)

    async def _update_reactions(self, board: list[dict], events_by_id: dict) -> None:
        sem = asyncio.Semaphore(8)

        async def one(row, ev, key):
            async with sem:
                try:
                    mv = await market.move_since(STOCK_BY_TICKER[row["ticker"]].yahoo, ev.first_seen)
                except Exception:  # noqa: BLE001
                    return
            self.reactions[key] = {"move_pct": mv, "_ts": time.time(), "since": ev.first_seen.isoformat()}
        jobs = []
        for row in board[:20]:
            ev = events_by_id.get(row["events"][0]["event_id"])
            if not ev or not ev.first_seen:
                continue
            key = f"{row['ticker']}|{ev.id}"
            cached = self.reactions.get(key)
            if cached and time.time() - cached["_ts"] < 240:
                continue
            jobs.append(one(row, ev, key))
        await asyncio.gather(*jobs)

    async def _update_briefs(self, events) -> None:
        if not llm.enabled():
            return
        changed = False
        for ev in events[:6]:
            key = f"{ev.id}|{min(len(ev.items), 10)}"
            if key in self.briefs:
                continue
            txt = await llm.brief(ev.label, [i["title"] for i in ev.items], ev.chain)
            if txt:
                self.briefs[key] = txt
                changed = True
                self._mark("ai_briefs", True, f"{len(self.briefs)} briefs")
        if changed:
            self.store.set("briefs", dict(list(self.briefs.items())[-200:]))

    async def _recompute(self, phys_task: asyncio.Task | None = None, intel_task: asyncio.Task | None = None) -> None:
        items = self.store.recent_items(36)
        if phys_task is None:
            phys_task = asyncio.create_task(asyncio.wait_for(physical.fetch_all(), timeout=limit(22, 45)))
        if intel_task is None:
            intel_task = asyncio.create_task(asyncio.wait_for(intel.fetch_all(), timeout=limit(18, 40)))
        outlook_task = (asyncio.create_task(asyncio.wait_for(outlook.build(self.snapshot), timeout=limit(10, 30)))
                        if self.snapshot.get("events") else None)
        weigh = None
        try:
            weigh = await asyncio.wait_for(jev.weigher(items, datetime.now(timezone.utc), budget_s=limit(9, 12)), timeout=limit(10, 15))
            if weigh is not None:
                got, want = jev.coverage()
                self._mark("jev", want == 0 or got / want >= 0.8,
                           f"{len(jev._answers)} headlines judged; key headlines now {got}/{want}")
        except Exception as e:  # noqa: BLE001
            logger.warning("Jev layer failed: %s", str(e) or type(e).__name__)
        now = datetime.now(timezone.utc)
        # physical evidence (satellites, ship counts, disasters, weather): extra items with explicit hits
        try:
            self.physical = await phys_task
            st = self.physical.get("status", {})
            ok = [k for k, v in st.items() if v.get("ok")]
            self._mark("satellite", bool(ok), f"{len(ok)}/{len(st)} feeds live, {len(self.physical.get('items', []))} alerts")
        except Exception as e:  # noqa: BLE001
            logger.warning("physical feeds failed: %s", str(e) or type(e).__name__)
            self._mark("satellite", False, (str(e) or type(e).__name__)[:120])
        try:
            self.intel = await intel_task
            st = self.intel.get("status", {})
            ok = [k for k, v in st.items() if v.get("ok")]
            usable = [k for k, v in st.items() if v.get("ok") is not None]  # not counting feeds blocked where you are
            off = [k for k in st if k not in usable]
            self._mark("intel", bool(ok), f"{len(ok)}/{len(usable)} feeds live, {len(self.intel.get('items', []))} alerts"
                                          + (f" ({', '.join(off)}: blocked by your internet provider)" if off else ""))
        except Exception as e:  # noqa: BLE001
            logger.warning("intel feeds failed: %s", str(e) or type(e).__name__)
            self._mark("intel", False, (str(e) or type(e).__name__)[:120])
        items = list(items) + list(self.physical.get("items", [])) + list(self.intel.get("items", []))
        # proven commodity outlooks (gold, crude, ...) feed the stocks they move
        try:
            if outlook_task is not None:
                self.outlook = await outlook_task
                items += outlook.signal_items(self.outlook)
        except Exception as e:  # noqa: BLE001
            logger.warning("commodity outlook failed: %s", str(e) or type(e).__name__)
        events = build_events(items, now=now, weigh=weigh)
        # what was already live a day ago: stories still running today are likely priced in
        yesterday = {e.id: e.intensity for e in build_events(items, now=now - timedelta(hours=24), weigh=weigh)}
        for ev in events:
            expand_signals(ev, self.betas, self.macro_quotes)
        try:
            await asyncio.wait_for(self._update_betas(events, budget=int(limit(16, 80))), timeout=limit(8, 45))
            for ev in events:
                expand_signals(ev, self.betas, self.macro_quotes)
        except Exception as e:  # noqa: BLE001
            logger.warning("beta update failed: %s", str(e) or type(e).__name__)
        board = stock_board(events)
        by_id = {e.id: e for e in events}
        missing = [STOCK_BY_TICKER[b["ticker"]].yahoo for b in board[:int(limit(30, 110))]
                   if b["ticker"] not in self.stock_quotes]

        async def board_quotes():
            if missing:
                q = await market.quotes(missing)
                self.stock_quotes.update({s.removesuffix(".NS"): v for s, v in q.items()})
        # quotes, price reactions and AI briefs are independent: run together, bounded
        for name, res in zip(("board quotes", "reactions", "briefs"), await asyncio.gather(
                asyncio.wait_for(board_quotes(), timeout=limit(8, 25)),
                asyncio.wait_for(self._update_reactions(board, by_id), timeout=limit(8, 25)),
                asyncio.wait_for(self._update_briefs(events), timeout=limit(8, 25)), return_exceptions=True)):
            if isinstance(res, BaseException):
                logger.warning("%s update failed: %s", name, str(res) or type(res).__name__)
        sat_only = {e.id for e in events if e.items and all(i.get("source") in ("satellite", "outlook", "intel") for i in e.items)}
        session_day = market.session_cutoff()
        for row in board:
            tot = sum(abs(e["score"]) for e in row["events"]) or 1
            row["satellite_share"] = round(sum(abs(e["score"]) for e in row["events"] if e["event_id"] in sat_only) / tot, 3)
            row["stale"] = round(sum(abs(e["score"]) for e in row["events"]
                                     if yesterday.get(e["event_id"], 0) >= 0.5 * (by_id[e["event_id"]].intensity or 1)) / tot, 3)
            sq = self.stock_quotes.get(row["ticker"])
            if sq:
                row["price"], row["change_pct"], row["spark"] = sq.get("price"), sq.get("change_pct"), sq.get("spark")
                row["prev_close"], row["day_open"] = market.close_before(sq, session_day), sq.get("day_open")
            ev_id = row["events"][0]["event_id"]
            r = self.reactions.get(f"{row['ticker']}|{ev_id}")
            if r and r.get("move_pct") is not None:
                mv = r["move_pct"]
                row["reaction_pct"] = mv
                row["reaction_since"] = r["since"]
                exp = 1 if row["net"] > 0 else -1
                row["reaction"] = "confirming" if mv * exp > 0.3 else "against" if mv * exp < -0.3 else "flat"

        # index view: net of index signals across events
        idx_net: dict[str, float] = {}
        for ev in events:
            for ix in ev.indices:
                idx_net[ix["symbol"]] = idx_net.get(ix["symbol"], 0) + ix["direction"] * ix["score"]
        indices = []
        for i in INDICES:
            q = self.index_quotes.get(i.symbol, {})
            net = round(idx_net.get(i.symbol, 0), 3)
            indices.append({"symbol": i.symbol, "name": i.name, **q, "net": net,
                            "bias": "bullish" if net > 0.03 else "bearish" if net < -0.03 else "neutral"})

        ev_dicts = []
        for ev in events[:80]:
            d = ev.to_dict()
            d["signals"] = d["signals"][:15]
            d["brief"] = self.briefs.get(f"{ev.id}|{min(len(ev.items), 10)}") or next(
                (v for k, v in reversed(list(self.briefs.items())) if k.startswith(ev.id + "|")), None)
            ev_dicts.append(d)

        self.snapshot = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "market": market_status(),
            "events": ev_dicts,
            "board": board,
            "indices": indices,
            "macro": [{"id": k, "label": MACRO[k][1], **v} for k, v in self.macro_quotes.items()],
            # newest first by publication time (arrival order mixes in GDELT backfill after a cold start)
            "headlines": sorted({h["url"]: h for h in self.headlines}.values(),
                                key=lambda h: h["published"], reverse=True)[:150],
            "conflicts": self.store.recent_conflicts(24, 500),
            "sources": self.status,
            "physical": {"layers": self.physical.get("layers", {}), "status": self.physical.get("status", {})},
            "intel": {"layers": self.intel.get("layers", {}), "status": self.intel.get("status", {})},
            "feeds": self.feed_status,
            "counts": {"items_36h": len(items), "events": len(events), "drivers": len(DRIVERS)},
            "jev": jev.health(),
            "status": "live",
        }


async def plan_snapshot(r: "SignalRunner", as_of: datetime) -> dict:
    """The board as it stood at `as_of` (e.g. 08:45 IST), rebuilt from stored news published by then,
    the way the backtest builds each morning (no betas or live macro moves, prices = yesterday's close).
    Used when nobody looked before the lock: the day's list is the real pre-open list, not a later one."""
    items = [i for i in r.store.recent_items(60) if i.published <= as_of]
    await jev._load_answers()  # a cold instance scores the lock with the saved Jev answers, as a warm one does
    if jev.enabled():  # and asks Jev about any key headline it lacks, so "no Jev, no trade" never trips on a restart
        try:
            await asyncio.wait_for(jev.judge_pending(items, as_of), timeout=limit(9, 60))
        except Exception as e:  # noqa: BLE001
            logger.warning("Jev top-up before the lock rebuild: %s", str(e) or type(e).__name__)
    weigh = jev.cached_weigh()
    events = build_events(items, now=as_of, weigh=weigh)
    yesterday = {e.id: e.intensity for e in build_events(items, now=as_of - timedelta(hours=24), weigh=weigh)}
    for ev in events:
        expand_signals(ev, {}, {})
    board = stock_board(events)
    by_id = {e.id: e for e in events}
    need = [STOCK_BY_TICKER[b["ticker"]].yahoo for b in board[:110] if b["ticker"] not in r.stock_quotes]
    if need:
        try:
            q = await asyncio.wait_for(market.quotes(need), timeout=limit(8, 25))
            r.stock_quotes.update({k.removesuffix(".NS"): v for k, v in q.items()})
        except Exception as e:  # noqa: BLE001
            logger.warning("plan snapshot quotes failed: %s", str(e) or type(e).__name__)
    session_day = market.session_cutoff(as_of)
    for row in board:
        tot = sum(abs(e["score"]) for e in row["events"]) or 1
        row["satellite_share"] = 0.0
        row["stale"] = round(sum(abs(e["score"]) for e in row["events"]
                                 if yesterday.get(e["event_id"], 0) >= 0.5 * (by_id[e["event_id"]].intensity or 1)) / tot, 3)
        sq = r.stock_quotes.get(row["ticker"]) or {}
        row["price"] = row["prev_close"] = market.close_before(sq, session_day)
    board = [b for b in board if b.get("price")]
    return {"generated_at": as_of.isoformat() + "|rebuilt", "market": {"open": False, "label": "PRE-OPEN (rebuilt)"},
            "events": [e.to_dict() for e in events[:80]], "board": board, "rebuilt_as_of": as_of.isoformat(),
            "jev": jev.health(list(jev.select_headlines(items, as_of)))}


runner = SignalRunner.__new__(SignalRunner)  # lazily initialised in get_runner()
_initialised = False


def get_runner() -> SignalRunner:
    global runner, _initialised
    if not _initialised:
        runner = SignalRunner()
        _initialised = True
    return runner
