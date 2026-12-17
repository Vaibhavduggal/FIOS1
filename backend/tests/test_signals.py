"""Tests for the real-time signal engine (no network: sources and market are mocked)."""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

from app.signals import market, sources
from app.signals.drivers import DRIVER_BY_ID, DRIVERS
from app.signals.engine import build_events, detect, expand_signals, simulate, stock_board
from app.signals.sources import Item, parse_event_rows, parse_gkg_rows, parse_rss
from app.signals.store import Store
from app.signals.universe import STOCK_BY_TICKER, STOCKS

NOW = datetime.now(timezone.utc)


def _item(title: str, source: str = "news", cred: float = 0.9, publisher: str = "Reuters", **kw) -> Item:
    return Item(source=source, title=title, url=f"https://x/{abs(hash(title))}", published=kw.pop("published", NOW),
                publisher=publisher, credibility=cred, **kw)


# ───────────── driver map integrity ─────────────

def test_driver_map_targets_resolve():
    tags = set().union(*(s.tags for s in STOCKS))
    for d in DRIVERS:
        for imp in d.impacts:
            kind, val = imp.target.split(":", 1)
            if kind == "tag":
                assert val in tags, f"{d.id}: tag {val} has no stocks"
            elif kind == "stock":
                assert val in STOCK_BY_TICKER, f"{d.id}: unknown stock {val}"
        for ch, _, _ in d.chains:
            assert ch in DRIVER_BY_ID, f"{d.id}: unknown chain {ch}"


# ───────────── detection ─────────────

@pytest.mark.parametrize("title,driver,direction", [
    ("Oil prices surge 4% after attacks on tankers", "crude_oil", 1),
    ("Brent crude slumps as OPEC+ agrees to raise output", "crude_oil", -1),
    ("OPEC+ agrees deeper output cut from January", "crude_oil", 1),
    ("Rupee hits record low of 91.2 against US dollar", "rupee_weak", 1),
    ("RBI cuts repo rate by 25 bps, signals more easing", "rbi_rates", -1),
    ("Trump announces 50% tariff on Indian goods", "us_trade_india", 1),
    ("Indian Army retaliates after Pakistan shelling along LoC", "india_pakistan", 1),
    ("Houthi rebels attack ship in Red Sea", "middle_east", 1),
    ("IMD forecasts above-normal monsoon for India", "monsoon", 1),
    ("Severe heatwave grips Delhi as peak power demand hits record", "heatwave", 1),
    ("SEBI tightens F&O rules and curbs weekly expiries", "sebi_fo", -1),
    ("Cyclone makes landfall in Gujarat", "india_disaster", 1),
    ("Wall Street tumbles as recession fears mount", "global_risk", 1),
    ("Federal Reserve hikes rates, signals more tightening", "us_rates", 1),
])
def test_detects_driver(title, driver, direction):
    hits = {(h.driver, h.direction) for h in detect(_item(title))}
    assert (driver, direction) in hits, hits


@pytest.mark.parametrize("title,ticker,direction", [
    ("HAL bags Rs 62,000 crore order for Tejas jets", "HAL", 1),
    ("Infosys Q3 profit jumps 12%, beats estimates", "INFY", 1),
    ("USFDA issues warning letter to Aurobindo Pharma unit", "AUROPHARMA", -1),
    ("Maruti Suzuki November sales fall 8%", "MARUTI", -1),
])
def test_detects_company_news(title, ticker, direction):
    hits = {(h.driver, h.direction) for h in detect(_item(title))}
    assert (f"company:{ticker}", direction) in hits, hits


@pytest.mark.parametrize("title", [
    "Oil prices steady ahead of Fed meeting",  # no direction
    "Titan submersible wreckage found",  # ambiguous alias without India context
    "Riverside County gas prices drop slightly",  # US petrol, not natural gas
    "False report prompts lockdown at high school",  # not a pandemic
    "Reliance Steel reports quarterly profit drop",  # not Reliance Industries
])
def test_no_false_positives(title):
    assert detect(_item(title, source="gdelt_gkg")) == []


def test_india_context_required_for_domestic_drivers():
    assert not any(h.driver == "heatwave" for h in detect(_item("Heatwave hits Spain", source="gdelt_gkg")))


# ───────────── events & signals ─────────────

def test_event_chain_reaches_omcs_and_scores_confidence():
    items = [
        _item("Houthi rebels attack tanker in Red Sea", publisher="Reuters"),
        _item("Houthis strike ship near Bab el-Mandeb, shipping diverted", publisher="Mint"),
        _item("Red Sea attack: Houthi missile hits vessel", publisher="Moneycontrol", cred=0.6),
    ]
    evs = build_events(items)
    me = next(e for e in evs if e.driver == "middle_east")
    assert me.sources == 3 and 0 < me.intensity <= 1 and 0 < me.confidence <= 1
    expand_signals(me)
    sig = {s["ticker"]: s for s in me.signals}
    assert sig["BPCL"]["direction"] == -1 and sig["BPCL"]["kind"] == "indirect"  # via crude
    assert sig["SCI"]["direction"] == 1  # shipping benefits directly
    assert any("Crude oil" in c for c in me.chain)
    assert any(i["symbol"] == "NIFTY50" and i["direction"] == -1 for i in me.indices)


def test_old_items_do_not_create_events():
    old = _item("Oil prices surge 5%", published=NOW - timedelta(hours=40))
    assert build_events([old]) == []


def test_recency_decay():
    fresh = build_events([_item("Oil prices surge 5%")])[0].intensity
    stale = build_events([_item("Oil prices surge 5%", published=NOW - timedelta(hours=8))])[0].intensity
    assert fresh > stale


def test_syndicated_duplicates_count_as_corroboration_once_each():
    items = [_item("Oil prices surge 5%", publisher=p) for p in ("Reuters", "Mint", "ET", "BS")]
    ev = build_events(items)[0]
    assert ev.sources == 4 and len(ev.items) == 1


def test_stock_board_nets_conflicting_events():
    evs = build_events([_item("Oil prices surge 5% on supply fears"), _item("Rupee hits record low against dollar")])
    for e in evs:
        expand_signals(e)
    board = {b["ticker"]: b for b in stock_board(evs)}
    assert board["BPCL"]["bias"] == "bearish"  # hurt by crude up AND rupee weakness
    assert board["INFY"]["bias"] == "bullish"  # rupee weakness helps IT


def test_beta_adjusts_confidence_and_implied_move():
    ev = build_events([_item("Oil prices surge 5% on supply fears")])[0]
    betas = {"BPCL.NS|BZ=F": {"beta": -0.5, "corr": -0.4, "n": 240, "t": -6.8},
             "ONGC.NS|BZ=F": {"beta": -0.3, "corr": -0.2, "n": 240, "t": -3.1}}  # history disagrees
    expand_signals(ev, betas, {"BRENT": {"change_pct": 4.0}})
    sig = {s["ticker"]: s for s in ev.signals}
    assert sig["BPCL"]["implied_move_pct"] == -2.0
    assert sig["BPCL"]["confidence"] > sig["ONGC"]["confidence"]
    assert "history_disagrees" in sig["ONGC"]["flags"]


def test_simulate_proxy_driver():
    res = simulate("crude_oil", 10, {"IOC.NS|BZ=F": {"beta": -0.4, "corr": -0.4, "n": 240, "t": -5}})
    ioc = next(s for s in res["signals"] if s["ticker"] == "IOC")
    assert ioc["direction"] == -1 and ioc["implied_move_pct"] == -4.0


# ───────────── parsers ─────────────

def _gkg_row(title: str, loc: str = "1#India#IN#IN##22#79#IN#10", domain: str = "economictimes.indiatimes.com"):
    r = [""] * 27
    r[0], r[1], r[3], r[4] = "1", "20261209191500", domain, "https://economictimes.indiatimes.com/a"
    r[8] = "ECON_OILPRICE,10;ENV_OIL,20"
    r[10] = loc
    r[14] = "Opec,12"
    r[15] = "-3.5,1,4.5,5,20,0,200"
    r[26] = f"<PAGE_TITLE>{title}</PAGE_TITLE>"
    return r


def test_parse_gkg():
    items = parse_gkg_rows([_gkg_row("Crude oil prices jump on OPEC cut &amp; supply fears"), ["short"]])
    assert len(items) == 1
    it = items[0]
    assert it.title.startswith("Crude oil prices jump on OPEC cut & supply")
    assert it.india and it.lat == 22 and it.tone == -3.5 and "ECON_OILPRICE" in it.themes
    hit = next(h for h in detect(it) if h.driver == "crude_oil")
    assert hit.direction == 1 and hit.strength > 0.7  # theme boost


def test_parse_events_conflict_layer():
    r = [""] * 61
    r[0], r[6], r[26], r[28], r[30], r[31], r[34] = "9", "PAKISTAN", "190", "19", "-10", "12", "-8"
    r[52], r[53], r[56], r[57], r[59] = "Kashmir, India", "IN", "34.1", "74.8", "20261209191500"
    r[60] = "https://news.example.com/world/pakistan-army-shells-villages-along-loc-12345"
    quiet = list(r)
    quiet[28] = "04"  # consult: not a conflict event
    ev = parse_event_rows([r, quiet])
    assert len(ev) == 1 and ev[0]["type"] == "Fight" and ev[0]["lat"] == 34.1
    assert "pakistan army shells villages" in ev[0]["headline"]


RSS = """<?xml version="1.0"?><rss><channel>
<item><title>RBI cuts repo rate by 25 bps - Mint</title><link>https://news.google.com/a</link>
<pubDate>Tue, 09 Dec 2026 10:00:00 GMT</pubDate><source url="https://www.livemint.com">Mint</source></item>
<item><title>Some blog says stocks up - Random Blog</title><link>https://news.google.com/b</link>
<pubDate>Tue, 09 Dec 2026 10:05:00 GMT</pubDate><source url="https://randomblog.com">Random Blog</source></item>
</channel></rss>"""


def test_parse_rss():
    items = parse_rss(RSS)
    assert items[0].title == "RBI cuts repo rate by 25 bps" and items[0].publisher == "Mint"
    assert items[0].credibility > items[1].credibility and items[0].india


# ───────────── market maths ─────────────

def test_beta_stats_recovers_known_beta():
    rnd = random.Random(1)
    x = {f"2026-01-{i:03d}": rnd.gauss(0, 0.02) for i in range(200)}
    y = {d: -0.5 * v + rnd.gauss(0, 0.005) for d, v in x.items()}
    b = market.beta_stats(y, x)
    assert abs(b["beta"] + 0.5) < 0.05 and b["corr"] < -0.8 and b["n"] == 200


def test_beta_stats_needs_enough_data():
    assert market.beta_stats({"a": 0.1}, {"a": 0.2}) is None


def test_shift_to_next_session():
    out = market.shift_to_next_session({"2026-01-05": 0.01, "2026-01-06": 0.02}, ["2026-01-06", "2026-01-07"])
    assert out == {"2026-01-06": 0.01, "2026-01-07": 0.02}


# ───────────── store & runner ─────────────

def test_store_roundtrip():
    s = Store(":memory:")
    it = _item("Oil prices surge 5%")
    assert s.add_items([it, it]) == 1
    back = s.recent_items()
    assert back[0].title == it.title and back[0].published == it.published
    s.set("k", {"a": 1})
    assert s.get("k") == {"a": 1}


def _offline(monkeypatch):
    """Keep runner tests off the network: no direct feeds, satellites, intel or commodity outlook."""
    from app.signals import intel, outlook, physical

    async def no_feeds(client=None, max_age_h=12):
        return [], {}

    async def empty_layers():
        return {"layers": {}, "status": {}, "items": []}

    async def no_outlook(snap):
        return {"commodities": []}
    monkeypatch.setattr(sources, "fetch_direct_feeds", no_feeds)
    monkeypatch.setattr(physical, "fetch_all", empty_layers)
    monkeypatch.setattr(intel, "fetch_all", empty_layers)
    monkeypatch.setattr(outlook, "build", no_outlook)


async def test_ensure_fresh_is_single_flight(monkeypatch):
    """Concurrent requests share one refresh instead of each running a full cycle."""
    import asyncio

    from app.signals.runner import SignalRunner
    r = SignalRunner(Store(":memory:"))
    calls = []

    async def fake_cycle(force=False):
        calls.append(1)
        await asyncio.sleep(0.05)
        r.snapshot = {"generated_at": datetime.now(timezone.utc).isoformat(), "status": "live"}
        return r.snapshot
    monkeypatch.setattr(r, "cycle", fake_cycle)
    snaps = await asyncio.gather(*[r.ensure_fresh(60) for _ in range(5)])
    assert len(calls) == 1 and all(s["status"] == "live" for s in snaps)
    await r.ensure_fresh(60)  # fresh now: no new cycle
    assert len(calls) == 1


async def test_runner_cycle_with_mocked_sources(monkeypatch):
    from app.signals.runner import SignalRunner

    async def fake_news(queries=None, window="1h", client=None):
        return [_item("Oil prices surge 5% after Hormuz threat"), _item("HAL bags Rs 5,000 crore order")]

    async def fake_quotes(symbols):
        return {s: {"price": 100.0, "prev_close": 99.0, "change_pct": 1.01, "spark": [99, 100]} for s in symbols}

    async def fake_none(*a, **k):
        return None

    async def fake_poll_gdelt(self):
        self._mark("gdelt", True, "mocked")

    monkeypatch.setattr(sources, "fetch_google_news", fake_news)
    monkeypatch.setattr(market, "quotes", fake_quotes)
    monkeypatch.setattr(market, "compute_beta", fake_none)
    monkeypatch.setattr(market, "move_since", fake_none)
    monkeypatch.setattr(SignalRunner, "_poll_gdelt", fake_poll_gdelt)
    _offline(monkeypatch)
    r = SignalRunner(Store(":memory:"))
    snap = await r.cycle(force=True)
    assert snap["status"] == "live" and snap["sources"]["news"]["ok"]
    drivers = {e["driver"] for e in snap["events"]}
    assert {"crude_oil", "middle_east", "company:HAL"} <= drivers
    assert snap["board"] and snap["indices"] and snap["macro"]
    assert len(snap["headlines"]) == 2


async def test_api_analyze_and_snapshot(client, monkeypatch):
    from app.signals import runner as runner_mod

    monkeypatch.setattr(runner_mod, "runner", runner_mod.SignalRunner(Store(":memory:")))
    monkeypatch.setattr(runner_mod, "_initialised", True)
    _offline(monkeypatch)

    async def nothing(*a, **k):
        return []

    async def no_quotes(symbols, ttl=90):
        return {}

    async def no_gdelt(self):
        self._mark("gdelt", True, "mocked")
    monkeypatch.setattr(sources, "fetch_google_news", nothing)
    monkeypatch.setattr(market, "quotes", no_quotes)
    monkeypatch.setattr(runner_mod.SignalRunner, "_poll_gdelt", no_gdelt)
    r = await client.post("/api/signals/analyze", json={"text": "Government imposes windfall tax on crude oil producers"})
    assert r.status_code == 200
    evs = r.json()["events"]
    assert evs and any(s["ticker"] == "ONGC" and s["direction"] == -1 for e in evs for s in e["signals"])
    r = await client.post("/api/signals/analyze", json={"text": "The weather was pleasant in the park today"})
    assert r.json()["events"] == [] and r.json()["note"]
    r = await client.get("/api/signals/snapshot")
    assert r.status_code == 200
    r = await client.get("/api/signals/drivers")
    assert len(r.json()) == len(DRIVERS)


def test_plan_snapshot_uses_only_news_before_the_lock(monkeypatch):
    import asyncio

    from app.signals import runner as runner_mod
    from app.signals.runner import SignalRunner

    # 08:45 IST yesterday: relative to now, because plan_snapshot reads the last 60 hours of stored news
    lock = (datetime.now(timezone.utc) - timedelta(days=1)).replace(hour=3, minute=15, second=0, microsecond=0)
    r = SignalRunner(Store(":memory:"))
    before = [_item(f"Crude oil prices surge as OPEC cuts output, report {i}", published=lock - timedelta(hours=2))
              for i in range(3)]
    after = [_item(f"RBI cuts repo rate in surprise move, report {i}", published=lock + timedelta(hours=1))
             for i in range(3)]
    r.store.add_items(before + after)

    async def quotes(syms, ttl=60):
        return {s: {"price": 110.0, "prev_close": 100.0} for s in syms}
    monkeypatch.setattr(runner_mod.market, "quotes", quotes)
    snap = asyncio.run(runner_mod.plan_snapshot(r, lock))
    drivers = {e["driver"] for e in snap["events"]}
    assert any("crude" in d for d in drivers) and not any("rbi" in d for d in drivers)
    assert snap["board"] and all(b["price"] == 100.0 for b in snap["board"])  # yesterday's close, not live
    assert snap["market"]["open"] is False


async def test_wire_feeds_fresh_news_into_the_engine(monkeypatch):
    """The fast wire re-checks the feeds, ingests new headlines, and a market-moving one makes the
    next snapshot request rebuild the indicators even though the snapshot is under 60 s old."""
    import asyncio

    from app.signals import sources as src
    from app.signals.runner import SignalRunner
    r = SignalRunner(Store(":memory:"))
    feed = [_item("Brent crude oil jumps 6% as OPEC cuts output", "news")]

    async def fake_feeds(*a, **k):
        return list(feed), {"x": len(feed)}
    monkeypatch.setattr(src, "fetch_direct_feeds", fake_feeds)
    calls = []

    async def fake_cycle(force=False):
        calls.append(1)
        r._dirty = False
        r.snapshot = {"generated_at": datetime.now(timezone.utc).isoformat()}
        return r.snapshot
    monkeypatch.setattr(r, "cycle", fake_cycle)
    r.snapshot = {"generated_at": (datetime.now(timezone.utc) - timedelta(seconds=20)).isoformat()}
    w = await r.wire(every=0)
    assert w["items"][0]["title"].startswith("Brent") and w["items"][0]["seen_at"] and r._dirty
    await r.ensure_fresh(60)
    assert calls == [1]  # rebuilt early because of the oil headline
    await asyncio.sleep(0)
    await r.ensure_fresh(60)
    assert calls == [1]  # nothing new: no rebuild
    w2 = await r.wire(every=0)
    assert len(w2["items"]) == 1  # the same headline is not ingested twice
