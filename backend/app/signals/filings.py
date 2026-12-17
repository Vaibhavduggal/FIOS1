"""India company news for reading: results, earnings calls, orders, deals, ratings, management and
regulatory news about the stocks FIOS covers.

SHOW ONLY. Nothing here reaches the signal engine, the playbook, the ledger or the learning pool:
the trade list is the same with or without this module. The backtest (scripts/bt_filings.py, a year of
NSE filings) found no filing type that pays to trade on calm days, so these are context for you, not
calls. Each kind carries what history says about it, so a headline is read with its track record.

Sources: Google News (three filings-focused searches, at most once every 10 minutes, never near the
08:45 lock and never while the main news search is rate-limited) and two direct company-news feeds
(Business Standard Companies, Economic Times Stocks).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.signals import sources
from app.signals.engine import _ALIASES
from app.signals.sources import Item

logger = logging.getLogger("fios.signals.filings")
IST = timezone(timedelta(hours=5, minutes=30))
TTL = 600  # seconds between fetches
MAX_AGE_H = 36

QUERIES = [
    '"Q3 results" OR "quarterly results" OR "net profit" OR "board meeting" results NSE',
    '"earnings call" OR concall OR "analyst meet" OR "management commentary" OR guidance India company',
    '"bags order" OR "secures order" OR "letter of award" OR acquisition OR "stake sale" OR QIP OR '
    '"rating upgrade" OR downgrade OR resigns OR "SEBI order" OR penalty OR USFDA',
]
FEEDS = [
    ("Business Standard Companies", "https://www.business-standard.com/rss/companies-101.rss"),
    ("Economic Times Stocks", "https://economictimes.indiatimes.com/markets/stocks/news/rssfeeds/2146842.cms"),
]

# (kind, label, pattern). First match wins, so the more specific kinds come first.
KINDS = [
    ("results_due", "Results due", r"board meeting\b.{0,60}\b(results?|consider)|results? (date|on \w+ \d)|to announce .{0,30}results"),
    ("call", "Earnings call", r"earnings call|con-?call|analyst(s)? (call|meet)|investor (call|meet)|management commentary|"
                              r"\bguidance\b|transcript"),
    ("results", "Results", r"\bq[1-4]\s*(fy\s?\d{2,4})?\s*(results?|earnings|net profit|pat|profit)|quarterly results|"
                           r"net profit|\bpat\b|profit (jumps|rises|falls|declines|surges|drops|slumps|up|down)|"
                           r"revenue (rises|falls|grows|declines)|ebitda"),
    ("rating", "Rating", r"\b(upgrade[sd]?|downgrade[sd]?)\b|\b(crisil|icra|care ratings|fitch|moody'?s|s&p)\b"),
    ("order", "Order", r"\b(bags?|wins?|secures?|bagged|won|receives?|bagging)\b.{0,40}\b(orders?|contracts?|deal)\b|"
                       r"letter of (award|intent)|order (worth|inflow|book)"),
    ("deal", "Deal", r"acqui(re|res|red|sition)|merger|demerger|stake (sale|buy|in)|block deal|bulk deal|\bqip\b|"
                     r"rights issue|fund ?rais|buyback|joint venture"),
    ("management", "Management", r"\b(resigns?|steps down|quits|appoint(s|ed)?|names? new|elevate[sd]?)\b.{0,40}"
                                 r"\b(ceo|md|cfo|chairman|chairperson|director|head)\b"),
    ("regulatory", "Regulatory", r"\bsebi\b.{0,30}\b(order|penalty|bars?|probe)|penalty|\bfined?\b|show.cause|"
                                 r"\braids?\b|tax demand|gst (notice|demand)|usfda|warning letter|form 483|\bed\b.{0,20}(probe|searches)"),
]
_KINDS = [(k, lbl, re.compile(p, re.I)) for k, lbl, p in KINDS]
UP = re.compile(r"\b(clears?|approvals?|jumps?|surges?|soars?|rises?|beats?|record|upgrade[sd]?|wins?|bags?|secures?|gains?|higher|"
                r"strong|growth|up \d)", re.I)
DOWN = re.compile(r"\b(falls?|drops?|slumps?|plunges?|misses?|declines?|downgrade[sd]?|loss|penalty|resigns?|"
                  r"warning|weak|lower|down \d|probe|raid)", re.I)

# What a year of NSE filings says (reports/bt_filings.json): the stock's open-to-close move vs the Nifty
# on the first session after the filing. Shown next to each kind; none of these is traded.
HISTORY = {
    "results": "Results days move about twice as much as normal (2.4% vs 1.2% open to close) with no reliable direction. "
               "FIOS shorts that happened to fall on results days were not worse; skipping them would have cost money.",
    "results_due": "Expect a bigger move than usual on the day. The backtest found no gain in skipping these stocks.",
    "call": "Earnings-call days move about as much as any other day (1.2%); no direction on average.",
    "order": "Buying on order-win news lost 0.25% a trade after costs over 300 cases (t -2.3): the gap at the open "
             "already prices it in, and the stock tends to fade. Don't chase these headlines.",
    "deal": "No reliable direction in 408 cases.",
    "rating": "Only 9 credit upgrades in a year: too few to trust.",
    "management": "Shorting on management exits made nothing (656 cases).",
    "regulatory": "Shorting on negative or regulatory filings did not pay on the calm days FIOS trades (+0.04%, t 0.3).",
}


def _kind(text: str) -> tuple[str, str] | None:
    for k, lbl, pat in _KINDS:
        if pat.search(text):
            return k, lbl
    return None


def _tone(text: str) -> int:
    u, d = len(UP.findall(text)), len(DOWN.findall(text))
    return 0 if u == d else (1 if u > d else -1)


def _stocks(text: str) -> list[str]:
    """Covered stocks a headline is about. Every source here is Indian company news, so context is given;
    short all-caps aliases (ITC, BEL, SAIL...) only count near the start, where the subject sits, so
    "penalty for ITC discrepancies" (input tax credit) is not ITC Ltd."""
    found: list[str] = []
    head = " ".join(text.split()[:5])
    for stock, pat, short in _ALIASES:
        if stock.ticker not in found and pat.search(head if short else text):
            found.append(stock.ticker)
    return found


def classify(items: list[Item]) -> list[dict]:
    """Company-news rows: only items naming 1 to 3 covered stocks and matching a kind (market wraps that
    name many stocks are left out). The same story from several outlets (same stocks, same kind) is one
    row: the newest headline, with how many sources carried it."""
    out: list[dict] = []
    by_key: dict[tuple, dict] = {}
    for it in sorted(items, key=lambda i: i.published, reverse=True):
        text = it.title
        kind = _kind(text)
        tickers = _stocks(text)
        if not kind or not 1 <= len(tickers) <= 3:
            continue
        key = (tuple(sorted(tickers)), kind[0])
        if key in by_key:
            by_key[key]["sources"] += 1
            continue
        row = {"title": text, "url": it.url, "publisher": it.publisher, "published": it.published.isoformat(),
               "kind": kind[0], "label": kind[1], "tone": _tone(text), "stocks": tickers, "sources": 1}
        by_key[key] = row
        out.append(row)
    return out


def _quiet_now(now: datetime) -> bool:
    """Keep out of the way of the 08:45 lock (and its rebuild) so this can never slow it down."""
    t = now.astimezone(IST)
    return (8, 30) <= (t.hour, t.minute) <= (8, 55)


_cache: dict = {"at": 0.0, "data": None}
_lock = asyncio.Lock()


async def _fetch(client: httpx.AsyncClient) -> tuple[list[Item], dict]:
    status: dict = {}
    cutoff = datetime.now(timezone.utc) - timedelta(hours=MAX_AGE_H)

    async def feed(name: str, url: str) -> list[Item]:
        try:
            r = await client.get(url, headers={"User-Agent": "Mozilla/5.0 (FIOS market monitor)"})
            r.raise_for_status()
            its = [i for i in sources.parse_rss(r.text, name, publisher_override=name) if i.published >= cutoff]
            status[name] = len(its)
            return its
        except Exception as e:  # noqa: BLE001
            status[name] = f"error: {str(e)[:60]}"
            return []

    async def google() -> list[Item]:
        if time.time() < sources._gn_backoff_until:  # the main news search was rate-limited: leave Google alone
            status["Google News (company)"] = "paused"
            return []
        out: list[Item] = []
        for q in QUERIES:  # one at a time: three light requests, never a burst
            try:
                r = await client.get("https://news.google.com/rss/search",
                                     params={"q": f"{q} when:1d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
                if r.status_code == 429:
                    status["Google News (company)"] = "rate-limited"
                    return out  # stop here; this does not pause the main news search
                r.raise_for_status()
                out.extend(i for i in sources.parse_rss(r.text, q) if i.published >= cutoff)
            except Exception as e:  # noqa: BLE001
                logger.warning("company news query failed (%s): %s", q[:30], str(e) or type(e).__name__)
        status.setdefault("Google News (company)", len(out))
        return out

    res = await asyncio.gather(google(), *[feed(n, u) for n, u in FEEDS])
    return [i for r in res for i in r], status


async def company_news(now: datetime | None = None) -> dict:
    """Recent company news for the covered stocks, cached for 10 minutes."""
    now = now or datetime.now(timezone.utc)
    data = _cache["data"]
    fresh = data is not None and time.time() - _cache["at"] < TTL
    if fresh or (data is not None and _quiet_now(now)):
        return data
    async with _lock:
        if _cache["data"] is not None and time.time() - _cache["at"] < TTL:
            return _cache["data"]
        t0 = time.time()
        async with httpx.AsyncClient(timeout=12, follow_redirects=True) as client:
            items, status = await _fetch(client)
        rows = classify(items)[:120]
        by_stock: dict[str, list[int]] = {}
        for n, r in enumerate(rows):
            for t in r["stocks"]:
                by_stock.setdefault(t, []).append(n)
        data = {
            "as_of": now.isoformat(), "items": rows, "by_stock": by_stock, "status": status,
            "fetch_ms": round((time.time() - t0) * 1000),
            "history": HISTORY,
            "note": "For reading only: FIOS does not trade on these. A year of NSE filings showed no filing type "
                    "that pays on the calm days FIOS trades (see each kind's history).",
        }
        _cache.update(at=time.time(), data=data)
        return data
