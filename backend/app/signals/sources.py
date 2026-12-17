"""
Free real-time sources.

  GDELT 2.0 (updates every 15 min, no key):
    - GKG:    every article GDELT saw in the last 15 min, with title, themes,
              locations (lat/lng), organisations and tone.
    - Events: CAMEO-coded events with action geo — the conflict/protest map layer.
  Google News RSS (near real time, no key): targeted India-market queries,
              which also surface statements by PIB, RBI, SEBI and ministries.
  X / Twitter (optional): official accounts via the X API v2 recent-search
              endpoint. X has no free read tier; set X_BEARER_TOKEN to enable.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import asyncio
import time
import logging
import os
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

from app.signals.geo import locate

logger = logging.getLogger("fios.signals.sources")
csv.field_size_limit(1 << 30)

UA = "Mozilla/5.0 (compatible; FIOS-signals/1.0)"
# GDELT's HTTP origin publishes instantly; the HTTPS mirror (Google Cloud Storage) lags
# ~30-45 min for GKG files. Try the origin first, then the mirror.
GDELT_BASES = ["http://data.gdeltproject.org/gdeltv2", "https://data.gdeltproject.org/gdeltv2"]

TRUSTED_PUBLISHERS = {
    "reuters", "bloomberg", "the economic times", "economic times", "economictimes", "mint", "livemint",
    "moneycontrol", "business standard", "hindu businessline", "the hindu businessline", "cnbc-tv18",
    "cnbctv18", "ndtv profit", "financial express", "the financial express", "press information bureau",
    "pib", "reserve bank of india", "sebi", "the hindu", "hindustan times", "times of india",
    "the times of india", "indian express", "the indian express", "associated press", "ap news", "bbc",
    "financial times", "wall street journal", "cnbc", "al jazeera", "nikkei asia", "zee business",
    "business today", "india today", "ani", "pti", "press trust of india",
}
OFFICIAL_DOMAINS = ("pib.gov.in", "rbi.org.in", "sebi.gov.in", "nseindia.com", "bseindia.com", "mea.gov.in")
INDIAN_DOMAINS = (".in", "indiatimes.com", "livemint.com", "moneycontrol.com", "business-standard.com",
                  "thehindu.com", "hindustantimes.com", "ndtv.com", "indianexpress.com", "news18.com",
                  "financialexpress.com", "thehindubusinessline.com", "zeebiz.com", "businesstoday.in")


@dataclass
class Item:
    source: str  # gdelt_gkg | gdelt_event | news | x
    title: str
    url: str
    published: datetime
    domain: str = ""
    publisher: str = ""
    text: str = ""
    lat: float | None = None
    lng: float | None = None
    country: str = ""
    tone: float | None = None
    themes: list[str] = field(default_factory=list)
    mentions: int = 1
    credibility: float = 0.5
    india: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return hashlib.sha1(f"{self.source}|{self.url or self.title}".encode()).hexdigest()[:16]

    @property
    def full_text(self) -> str:
        return f"{self.title}. {self.text}" if self.text and self.text != self.title else self.title


def _domain(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").removeprefix("www.")
    except Exception:
        return ""


def _is_indian_domain(d: str) -> bool:
    return any(d.endswith(x) for x in INDIAN_DOMAINS)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=15.0), headers={"User-Agent": UA}, follow_redirects=True)


# ═══════════════════════════════ GDELT ═══════════════════════════════

async def gdelt_latest_urls(client: httpx.AsyncClient) -> dict[str, str]:
    text, last_err = None, None
    for base in GDELT_BASES:
        try:
            r = await client.get(f"{base}/lastupdate.txt", timeout=10)
            r.raise_for_status()
            text = r.text
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
    if text is None:
        raise RuntimeError(f"GDELT lastupdate unreachable: {last_err}")
    out = {}
    for line in text.strip().splitlines():
        parts = line.split()
        if len(parts) == 3:
            url = parts[2]
            if ".export." in url:
                out["export"] = url
            elif ".gkg." in url:
                out["gkg"] = url
            elif ".mentions." in url:
                out["mentions"] = url
    return out


async def _download_zip_rows(client: httpx.AsyncClient, url: str, fallback_slots: int = 4) -> tuple[str, list[list[str]]]:
    """Download a GDELT zip from the HTTP origin, else the HTTPS mirror, stepping back
    15 min at a time while the newest slot hasn't propagated to the mirror yet."""
    m = re.search(r"/(\d{14})\.", url)
    stamps = [m.group(1)] if m else []
    if m:
        t = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
        for i in range(1, fallback_slots + 1):
            stamps.append((t - timedelta(minutes=15 * i)).strftime("%Y%m%d%H%M%S"))
    last_err: Exception | None = None
    path = url.split("/gdeltv2/", 1)[-1]
    for st in stamps or [None]:
        p = path.replace(m.group(1), st) if (m and st) else path
        for base in GDELT_BASES:
            try:
                r = await client.get(f"{base}/{p}")
                if r.status_code == 404:
                    last_err = last_err or RuntimeError(f"{p} not published yet")
                    continue
                r.raise_for_status()
                z = zipfile.ZipFile(io.BytesIO(r.content))
                with z.open(z.namelist()[0]) as fh:
                    rows = list(csv.reader(io.TextIOWrapper(fh, "utf-8", errors="replace"), delimiter="\t"))
                return st or "", rows
            except Exception as e:  # noqa: BLE001
                last_err = e
    raise RuntimeError(f"GDELT download failed for {url}: {last_err}")


_TITLE_RE = re.compile(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>", re.S)


def parse_gkg_rows(rows: list[list[str]]) -> list[Item]:
    items: list[Item] = []
    for r in rows:
        if len(r) < 27:
            continue
        m = _TITLE_RE.search(r[26])
        title = html.unescape(m.group(1).strip()) if m else ""
        if not title or len(title) < 15:
            continue
        url = r[4]
        try:
            pub = datetime.strptime(r[1], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            pub = datetime.now(timezone.utc)
        themes = sorted({t.split(",")[0] for t in r[8].split(";") if t})
        # locations: pick the most frequently mentioned one
        locs: dict[str, list] = {}
        india = False
        for loc in r[10].split(";"):
            p = loc.split("#")
            if len(p) >= 8 and p[5] and p[6]:
                key = p[1]
                if key not in locs:
                    locs[key] = [0, float(p[5]), float(p[6]), p[2]]
                locs[key][0] += 1
                if p[2] == "IN":
                    india = True
        lat = lng = None
        country = ""
        if locs:
            best = max(locs.values(), key=lambda v: v[0])
            _, lat, lng, country = best
        tone = None
        try:
            tone = float(r[15].split(",")[0]) if r[15] else None
        except ValueError:
            pass
        dom = r[3] or _domain(url)
        india = india or _is_indian_domain(dom)
        orgs = sorted({o.split(",")[0] for o in r[14].split(";") if o})[:15]
        items.append(Item(
            source="gdelt_gkg", title=title, url=url, published=pub, domain=dom, publisher=dom,
            text=title, lat=lat, lng=lng, country=country, tone=tone, themes=themes,
            credibility=0.85 if dom.endswith(OFFICIAL_DOMAINS) else 0.55, india=india,
            extra={"orgs": orgs},
        ))
    return items


CAMEO_ROOT = {
    "13": "Threaten", "14": "Protest", "15": "Military posture", "16": "Reduce relations / sanctions",
    "17": "Coerce", "18": "Assault", "19": "Fight", "20": "Mass violence",
}


def parse_event_rows(rows: list[list[str]], min_mentions: int = 4) -> list[dict]:
    """Conflict/protest events with action geo — for the map's conflict layer."""
    out = []
    for r in rows:
        if len(r) < 61:
            continue
        root = r[28]
        if root not in CAMEO_ROOT:
            continue
        try:
            mentions = int(r[31] or 0)
            lat, lng = float(r[56]), float(r[57])
        except ValueError:
            continue
        if mentions < min_mentions:
            continue
        slug = _url_slug(r[60])
        out.append({
            "id": r[0], "type": CAMEO_ROOT[root], "root": root, "code": r[26],
            "actor1": r[6], "actor2": r[16], "place": r[52], "country": r[53],
            "lat": lat, "lng": lng, "goldstein": float(r[30] or 0), "mentions": mentions,
            "tone": float(r[34] or 0), "url": r[60], "headline": slug, "ts": r[59],
        })
    return out


def _url_slug(url: str) -> str:
    path = urlparse(url).path
    parts = [p for p in path.split("/") if p]
    best = max(parts, key=len) if parts else ""
    best = re.sub(r"\.(html?|php|aspx?)$", "", best)
    best = re.sub(r"[-_]+", " ", best)
    best = re.sub(r"\b\d{5,}\b", "", best).strip()
    return best if len(best) > 15 and " " in best else ""


def slot_range(newest: str, n: int) -> list[str]:
    """The n 15-minute GDELT slot stamps ending at (and including) newest."""
    try:
        t = datetime.strptime(newest, "%Y%m%d%H%M%S")
    except (TypeError, ValueError):
        return []
    return [(t - timedelta(minutes=15 * i)).strftime("%Y%m%d%H%M%S") for i in range(n)]


async def fetch_gkg_slot(client: httpx.AsyncClient, stamp: str) -> list[Item]:
    """One historical GKG 15-minute file (empty list if GDELT never published it)."""
    for base in GDELT_BASES:
        r = await client.get(f"{base}/{stamp}.gkg.csv.zip")
        if r.status_code == 404:
            return []
        if r.status_code == 200:
            z = zipfile.ZipFile(io.BytesIO(r.content))
            with z.open(z.namelist()[0]) as fh:
                rows = list(csv.reader(io.TextIOWrapper(fh, "utf-8", errors="replace"), delimiter="\t"))
            return parse_gkg_rows(rows)
    raise RuntimeError(f"GKG slot {stamp} unavailable")


async def fetch_gdelt(client: httpx.AsyncClient | None = None, slots_back: int = 0) -> tuple[str, list[Item], list[dict]]:
    """Returns (slot_timestamp, gkg_items, conflict_events). slots_back>0 also loads older 15-min slots."""
    own = client is None
    client = client or _client()
    try:
        urls = await gdelt_latest_urls(client)
        slot, gkg_rows = await _download_zip_rows(client, urls["gkg"])
        if slots_back and slot:
            def slot_of(u: str) -> str:
                return u.rsplit("/", 1)[-1][:14]

            t = datetime.strptime(slot, "%Y%m%d%H%M%S")
            for i in range(1, slots_back + 1):
                st = (t - timedelta(minutes=15 * i)).strftime("%Y%m%d%H%M%S")
                try:
                    _, older = await _download_zip_rows(client, urls["gkg"].replace(slot_of(urls["gkg"]), st), 0)
                    gkg_rows.extend(older)
                except Exception as e:  # noqa: BLE001
                    logger.warning("GDELT backfill slot %s failed: %s", st, str(e) or type(e).__name__)
        items = parse_gkg_rows(gkg_rows)
        events: list[dict] = []
        try:
            _, ev_rows = await _download_zip_rows(client, urls["export"])
            events = parse_event_rows(ev_rows)
        except Exception as e:  # noqa: BLE001
            logger.warning("GDELT events export failed: %s", str(e) or type(e).__name__)
        logger.info("GDELT slot %s: %d articles, %d conflict events", slot, len(items), len(events))
        return slot, items, events
    finally:
        if own:
            await client.aclose()


# ═══════════════════════════════ Google News RSS ═══════════════════════════════

NEWS_QUERIES = [
    'Sensex OR Nifty OR "Indian stocks" OR "Dalal Street"',
    '"Reserve Bank of India" OR RBI OR SEBI',
    'crude oil OR Brent OR OPEC',
    'rupee dollar OR "Indian rupee"',
    'India tariff OR "trade deal" India OR Trump India',
    'India Pakistan OR LoC OR Kashmir attack',
    'Hormuz OR "Red Sea" OR Houthi OR Iran Israel',
    'monsoon OR heatwave OR cyclone India IMD',
    '"bags order" OR "wins order" OR USFDA OR "Q3 results" OR "share price" India',
    'India China border OR "rare earth" China export',
    'Fed rate OR "Wall Street" OR "FII selling" OR "FPI outflow"',
    '"cabinet approves" OR "government approves" OR "ministry" India policy',
    'site:pib.gov.in',
    'defence ministry India order OR DAC approves',
]


def parse_rss(xml_text: str, query: str = "", publisher_override: str = "", cred_override: float | None = None) -> list[Item]:
    import feedparser

    feed = feedparser.parse(xml_text)
    items: list[Item] = []
    for e in feed.entries:
        raw_title = html.unescape((e.get("title") or "").strip())
        if not raw_title:
            continue
        publisher = publisher_override
        src = e.get("source")
        if not publisher and src and hasattr(src, "get"):
            publisher = (src.get("title") or "").strip()
        title = raw_title
        if publisher_override:
            pass
        elif publisher and raw_title.endswith(f" - {publisher}"):
            title = raw_title[: -len(publisher) - 3].strip()
        elif " - " in raw_title and not publisher:
            title, publisher = raw_title.rsplit(" - ", 1)
        try:
            pub = parsedate_to_datetime(e.get("published", "")).astimezone(timezone.utc)
        except Exception:  # noqa: BLE001
            pub = datetime.now(timezone.utc)
        src_url = ""
        if src and hasattr(src, "get"):
            src_url = src.get("href", "") or ""
        dom = _domain(src_url) or _domain(e.get("link", ""))
        pl = publisher.lower()
        cred = 0.9 if (pl in TRUSTED_PUBLISHERS or dom.endswith(OFFICIAL_DOMAINS)) else 0.6
        if dom.endswith(OFFICIAL_DOMAINS) or pl in ("press information bureau", "pib", "reserve bank of india", "sebi"):
            cred = 1.0
        if cred_override is not None:
            cred = cred_override
        geo = locate(title)
        items.append(Item(
            source="news", title=title, url=e.get("link", ""), published=pub, domain=dom,
            publisher=publisher, text=title, credibility=cred,
            lat=geo[0] if geo else None, lng=geo[1] if geo else None, country=geo[2] if geo else "",
            india=_is_indian_domain(dom), extra={"query": query},
        ))
    return items


_gn_backoff_until = 0.0  # Google News rate-limits bursts (HTTP 429): stay away for a while after one


async def fetch_google_news(queries: list[str] | None = None, window: str = "1h",
                            client: httpx.AsyncClient | None = None) -> list[Item]:
    """Google News RSS per query, 4 at a time. On a 429 the remaining queries are skipped and Google is
    left alone for 10 minutes (the direct publisher feeds and GDELT keep the news flowing)."""
    global _gn_backoff_until
    if time.time() < _gn_backoff_until:
        return []
    own = client is None
    client = client or _client()
    out: list[Item] = []
    sem = asyncio.Semaphore(4)

    async def one(q: str) -> None:
        global _gn_backoff_until
        if time.time() < _gn_backoff_until:
            return
        async with sem:
            if time.time() < _gn_backoff_until:
                return
            try:
                r = await client.get(
                    "https://news.google.com/rss/search",
                    params={"q": f"{q} when:{window}", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"},
                )
                if r.status_code == 429:
                    _gn_backoff_until = time.time() + 600
                    logger.warning("Google News rate-limited us: pausing it for 10 minutes")
                    return
                r.raise_for_status()
                out.extend(parse_rss(r.text, q))
            except Exception as e:  # noqa: BLE001
                logger.warning("Google News query failed (%s): %s", q, str(e) or type(e).__name__)

    try:
        await asyncio.gather(*[one(q) for q in (queries or NEWS_QUERIES)])
        return out
    finally:
        if own:
            await client.aclose()


# Direct publisher feeds (World Monitor-style tiered sources): faster than waiting for Google News
# to index them. (publisher, url, credibility tier). Moneycontrol's RSS feeds stopped updating in 2024.
DIRECT_FEEDS = [
    ("Economic Times Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms", 0.9),
    ("Mint Markets", "https://www.livemint.com/rss/markets", 0.9),
    ("Business Standard Markets", "https://www.business-standard.com/rss/markets-106.rss", 0.9),
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", 0.9),
    ("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml", 0.9),
    ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml", 0.8),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html", 0.85),
]


async def fetch_direct_feeds(client: httpx.AsyncClient | None = None, max_age_h: float = 12) -> tuple[list[Item], dict]:
    """All DIRECT_FEEDS concurrently. Returns (items, {publisher: count or error})."""
    own = client is None
    client = client or _client()
    status: dict = {}
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_h)

    async def one(name, url, cred):
        try:
            r = await client.get(url, headers={"User-Agent": "Mozilla/5.0 (FIOS market monitor)"})
            r.raise_for_status()
            its = [i for i in parse_rss(r.text, name, publisher_override=name, cred_override=cred) if i.published >= cutoff]
            status[name] = len(its)
            return its
        except Exception as e:  # noqa: BLE001
            status[name] = f"error: {str(e)[:60]}"
            return []
    try:
        res = await asyncio.gather(*[one(*f) for f in DIRECT_FEEDS])
        return [i for r in res for i in r], status
    finally:
        if own:
            await client.aclose()


# ═══════════════════════════════ X (Twitter) ═══════════════════════════════

DEFAULT_X_ACCOUNTS = [
    "PIB_India", "RBI", "SEBI_India", "FinMinIndia", "narendramodi", "PMOIndia", "PiyushGoyal",
    "DefenceMinIndia", "MEAIndia", "HardeepSPuri", "nsitharaman", "realDonaldTrump", "POTUS",
    "Reuters", "ReutersIndia", "business", "IMDWeather",
]


def x_enabled() -> bool:
    return bool(os.getenv("X_BEARER_TOKEN"))


async def fetch_x(since_id: str | None = None, accounts: list[str] | None = None,
                  client: httpx.AsyncClient | None = None) -> tuple[list[Item], str | None]:
    """Recent posts from official accounts. Billed per post returned (pay-per-use)."""
    token = os.getenv("X_BEARER_TOKEN")
    if not token:
        return [], since_id
    accts = accounts or [a.strip() for a in os.getenv("X_ACCOUNTS", "").split(",") if a.strip()] or DEFAULT_X_ACCOUNTS
    query = "(" + " OR ".join(f"from:{a}" for a in accts) + ") -is:retweet -is:reply"
    params = {
        "query": query[:1024],
        "max_results": int(os.getenv("X_MAX_RESULTS", "25")),
        "tweet.fields": "created_at,author_id,public_metrics",
        "expansions": "author_id",
        "user.fields": "username,name,verified",
    }
    if since_id:
        params["since_id"] = since_id
    own = client is None
    client = client or _client()
    try:
        r = await client.get("https://api.x.com/2/tweets/search/recent", params=params,
                             headers={"Authorization": f"Bearer {token}"})
        if r.status_code in (401, 402, 403, 429):
            logger.warning("X API returned %s: %s", r.status_code, r.text[:200])
            return [], since_id
        r.raise_for_status()
        data = r.json()
        users = {u["id"]: u for u in data.get("includes", {}).get("users", [])}
        items = []
        for t in data.get("data", []):
            u = users.get(t.get("author_id"), {})
            handle = u.get("username", "")
            text = t.get("text", "")
            geo = locate(text)
            pm = t.get("public_metrics", {})
            items.append(Item(
                source="x", title=text[:280], url=f"https://x.com/{handle}/status/{t['id']}",
                published=datetime.fromisoformat(t["created_at"].replace("Z", "+00:00")),
                domain="x.com", publisher=f"@{handle}", text=text,
                credibility=1.0 if handle in DEFAULT_X_ACCOUNTS[:11] else 0.8,
                lat=geo[0] if geo else None, lng=geo[1] if geo else None, country=geo[2] if geo else "",
                mentions=1 + int(pm.get("retweet_count", 0)) // 50, india=True,
            ))
        newest = data.get("meta", {}).get("newest_id") or since_id
        return items, newest
    finally:
        if own:
            await client.aclose()
