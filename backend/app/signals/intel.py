"""
World Monitor-style intelligence feeds beyond news and satellites:

  prediction  Polymarket odds on the questions that move Indian stocks (Fed, Iran/Israel, Hormuz,
              Russia-Ukraine, tariffs, China-Taiwan, oil, recession). A sharp 24h odds move is a
              leading signal ("prediction leading" in World Monitor).
  quakes      USGS earthquakes M5.8+ in the last day near India, the Gulf or East Asia.
  military    live military aircraft (adsb.lol) counted in four hotspot boxes; a count well above
              the box's own recent median is a "military surge".
  positioning CFTC managed-money net position in gold and WTI crude (weekly), and its change.

Prediction, quake and surge alerts become engine items with explicit driver hits. None of these
are backtested yet, so stocks driven mainly by them are shown but never marked tradable.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import statistics
import time
from datetime import datetime, timezone

import httpx

from app.signals.sources import Item

logger = logging.getLogger(__name__)
UA = {"User-Agent": "FIOS/1.0 (market research)"}
_cache: dict[str, tuple[float, object]] = {}

# (pattern on the market question, driver, direction of the driver when "Yes" gets MORE likely)
PREDICTION_MAP: list[tuple[str, str, int]] = [
    (r"\bfed\b.*\b(cut|lower|decrease)", "us_rates", -1),
    (r"\bfed\b.*\b(hike|raise|increase)", "us_rates", +1),
    (r"\b(iran|israel|hezbollah|houthi|hormuz|gaza)\b.*\b(strike|attack|war|invade|close|ceasefire)", "middle_east", +1),
    (r"\bceasefire\b.*\b(iran|israel|gaza|hamas|hezbollah)\b|\b(iran|israel|gaza)\b.*\bceasefire\b", "middle_east", -1),
    (r"\b(russia|ukraine|putin|zelensky)\b.*\b(ceasefire|peace|deal)\b", "russia_ukraine", -1),
    (r"\b(russia|ukraine)\b.*\b(attack|offensive|nato)\b", "russia_ukraine", +1),
    (r"\btariff", "us_trade_india", +1),
    (r"\b(china|pla)\b.*\b(taiwan)\b|\btaiwan\b.*\b(invade|blockade)", "global_risk", +1),
    (r"\brecession\b", "global_risk", +1),
    (r"\b(oil|brent|wti|crude)\b.*\b(above|over|reach|hit)\b", "crude_oil", +1),
    (r"\b(oil|brent|wti|crude)\b.*\b(below|under)\b", "crude_oil", -1),
    (r"\bgold\b.*\b(above|over|reach|hit)\b", "gold", +1),
    (r"\b(india|pakistan|modi)\b.*\b(war|strike|attack|conflict)\b", "india_pakistan", +1),
]
HOTSPOTS = {  # name: (lat_min, lat_max, lng_min, lng_max, driver)
    "Persian Gulf / Iran": (22, 33, 46, 62, "middle_east"),
    "Red Sea / Yemen": (11, 22, 36, 46, "middle_east"),
    "India-Pakistan border": (23, 36, 67, 78, "india_pakistan"),
    "Taiwan Strait / S. China Sea": (15, 27, 112, 124, "global_risk"),
    "Black Sea / Ukraine": (43, 53, 28, 41, "russia_ukraine"),
}
QUAKE_REGIONS = {  # name: (lat_min, lat_max, lng_min, lng_max, [(driver, dir)])
    "India / Himalaya": (6, 37, 68, 98, [("india_disaster", 1)]),
    "Gulf / Iran": (22, 40, 44, 63, [("crude_oil", 1), ("middle_east", 1)]),
    "Taiwan / Japan": (20, 46, 118, 146, [("global_risk", 1)]),
}
CFTC_CODES = {"GOLD": "088691", "WTI": "067651"}


def _item(title: str, hits: list[tuple[str, int, float]], kind: str, url: str = "", lat=None, lng=None,
          detail: dict | None = None, published: datetime | None = None) -> Item:
    return Item(source="intel", title=title, url=url, published=published or datetime.now(timezone.utc),
                publisher=kind, domain=kind, lat=lat, lng=lng, credibility=0.8, india=True,
                extra={"hits": hits, "intel": detail or {}})


# ───────────────────────── prediction markets ─────────────────────────

def classify_market(question: str) -> tuple[str, int] | None:
    q = question.lower()
    for pat, drv, d in PREDICTION_MAP:
        if re.search(pat, q):
            return drv, d
    return None


def prediction_signals(markets: list[dict], min_move: float = 0.05, min_vol: float = 25000) -> tuple[list[Item], list[dict]]:
    rows, items = [], []
    for m in markets:
        q = m.get("question") or ""
        cls = classify_market(q)
        if not cls:
            continue
        try:
            prices = json.loads(m.get("outcomePrices") or "[]")
            p_yes = float(prices[0]) if prices else None
        except (ValueError, TypeError):
            p_yes = None
        chg = m.get("oneDayPriceChange")
        vol = float(m.get("volume24hr") or 0)
        if p_yes is None:
            continue
        drv, d = cls
        row = {"question": q, "p_yes": round(p_yes, 3), "change_24h": chg, "volume_24h": round(vol),
               "driver": drv, "yes_means": "up" if d > 0 else "down",
               "url": f"https://polymarket.com/event/{m.get('slug', '')}"}
        rows.append(row)
        if chg is not None and abs(chg) >= min_move and vol >= min_vol:
            direction = d if chg > 0 else -d
            items.append(_item(
                f"Prediction market: \"{q}\" Yes odds {p_yes - chg:.0%} → {p_yes:.0%} ({chg * 100:+.0f} pts in 24h)",
                [(drv, direction, min(1.0, 0.4 + abs(chg) * 4))], "Polymarket", row["url"], detail=row))
    rows.sort(key=lambda r: -(r["volume_24h"] or 0))
    return items, rows[:40]


BLOCKED_NOTE = "blocked by your internet provider (Polymarket is not reachable from India); FIOS skips it"
_blocked = {"until": 0.0}  # unreachable (an ISP block, not an outage): retry every 6 h, not every refresh


class Unreachable(Exception):
    pass


async def predictions(client: httpx.AsyncClient) -> tuple[list[Item], list[dict]]:
    try:
        r = await client.get("https://gamma-api.polymarket.com/markets",
                             params={"active": "true", "closed": "false", "order": "volume24hr",
                                     "ascending": "false", "limit": 300},
                             timeout=httpx.Timeout(20, connect=8))
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        _blocked["until"] = time.time() + 6 * 3600
        raise Unreachable(BLOCKED_NOTE) from e
    r.raise_for_status()
    _blocked["until"] = 0.0
    return prediction_signals(r.json())


# ───────────────────────── earthquakes ─────────────────────────

def quake_signals(geo: dict, min_mag: float = 5.8) -> tuple[list[Item], list[dict]]:
    items, rows = [], []
    for f in geo.get("features", []):
        p, g = f.get("properties", {}), (f.get("geometry") or {}).get("coordinates") or [None, None]
        mag, lng, lat = p.get("mag"), g[0], g[1]
        if mag is None or lat is None or mag < min_mag:
            continue
        for region, (a, b, c, d, hits) in QUAKE_REGIONS.items():
            if a <= lat <= b and c <= lng <= d:
                when = datetime.fromtimestamp(p.get("time", 0) / 1000, timezone.utc)
                row = {"place": p.get("place"), "mag": mag, "region": region, "time": when.isoformat(),
                       "lat": lat, "lng": lng, "url": p.get("url")}
                rows.append(row)
                items.append(_item(f"USGS: M{mag:.1f} earthquake, {p.get('place')} ({region})",
                                   [(h, s, min(1.0, (mag - 5.0) / 2.5)) for h, s in hits], "USGS",
                                   p.get("url") or "", lat, lng, row, when))
    return items, rows


async def quakes(client: httpx.AsyncClient) -> tuple[list[Item], list[dict]]:
    r = await client.get("https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson")
    r.raise_for_status()
    return quake_signals(r.json())


# ───────────────────────── military flights ─────────────────────────

def count_hotspots(aircraft: list[dict]) -> dict[str, int]:
    out = {k: 0 for k in HOTSPOTS}
    for a in aircraft:
        lat, lng = a.get("lat"), a.get("lon")
        if lat is None or lng is None:
            continue
        for k, (la, lb, ga, gb, _) in HOTSPOTS.items():
            if la <= lat <= lb and ga <= lng <= gb:
                out[k] += 1
    return out


def surge_signals(counts: dict[str, int], history: dict[str, list[int]]) -> tuple[list[Item], list[dict]]:
    items, rows = [], []
    for k, n in counts.items():
        hist = history.get(k, [])
        base = statistics.median(hist) if len(hist) >= 12 else None
        surge = base is not None and n >= max(6, 2 * base)
        rows.append({"hotspot": k, "now": n, "median": base, "samples": len(hist), "surge": surge})
        if surge:
            items.append(_item(f"Military flight surge: {n} military aircraft over {k} vs usual {base:.0f}",
                               [(HOTSPOTS[k][4], 1, min(1.0, 0.5 + (n / max(base, 1) - 2) * 0.25))], "adsb.lol",
                               "https://globe.adsb.lol/", detail=rows[-1]))
    return items, rows


_mil_hist: tuple[float, dict] | None = None


async def military(client: httpx.AsyncClient) -> tuple[list[Item], list[dict]]:
    from app.signals import ledger  # persistent store for the hotspot baselines

    r = await client.get("https://api.adsb.lol/v2/mil")
    r.raise_for_status()
    counts = count_hotspots(r.json().get("ac", []))
    # The baseline lives in Blob storage, whose free plan allows ~2,000 writes and ~10,000 reads a
    # month: read it once per instance (re-read every 2 h), add one sample every 2 h (14 days kept).
    global _mil_hist
    if _mil_hist is None or time.time() - _mil_hist[0] > 7200:
        try:
            _mil_hist = (time.time(), await ledger._get("intel/mil_history.json") or {})
        except Exception:  # noqa: BLE001
            _mil_hist = (time.time(), (_mil_hist or (0, {}))[1])
    hist = _mil_hist[1]
    items, rows = surge_signals(counts, hist)
    last = hist.get("_last")
    if not last or time.time() - last > 7200:
        for k, n in counts.items():
            hist[k] = (hist.get(k, []) + [n])[-168:]
        hist["_last"] = time.time()
        try:
            await ledger._put("intel/mil_history.json", hist)
        except Exception as e:  # noqa: BLE001
            logger.warning("military history save failed: %s", str(e) or type(e).__name__)
    return items, rows


# ───────────────────────── CFTC positioning ─────────────────────────

def positioning_rows(code_rows: dict[str, list[dict]]) -> list[dict]:
    out = []
    for name, rs in code_rows.items():
        pts = []
        for r in rs:
            try:
                net = float(r["m_money_positions_long_all"]) - float(r["m_money_positions_short_all"])
                oi = float(r["open_interest_all"])
                pts.append((r["report_date_as_yyyy_mm_dd"][:10], net, oi))
            except (KeyError, ValueError, TypeError):
                continue
        if len(pts) < 2:
            continue
        pts.sort()
        d, net, oi = pts[-1]
        out.append({"market": name, "date": d, "managed_money_net": round(net), "pct_of_oi": round(net / oi * 100, 1),
                    "change_1w": round(net - pts[-2][1]), "change_4w": round(net - pts[max(0, len(pts) - 5)][1])})
    return out


async def positioning(client: httpx.AsyncClient) -> tuple[list[Item], list[dict]]:
    got = {}
    for name, code in CFTC_CODES.items():
        r = await client.get("https://publicreporting.cftc.gov/resource/72hh-3qpy.json",
                             params={"cftc_contract_market_code": code, "$order": "report_date_as_yyyy_mm_dd DESC",
                                     "$limit": 8})
        r.raise_for_status()
        got[name] = r.json()
    return [], positioning_rows(got)


# ───────────────────────── all ─────────────────────────

async def fetch_all() -> dict:
    hit = _cache.get("all")
    if hit and time.time() - hit[0] < 900:
        return hit[1]  # type: ignore[return-value]
    out: dict = {"items": [], "layers": {}, "status": {}}
    async with httpx.AsyncClient(timeout=20, headers=UA, follow_redirects=True) as c:
        jobs = {"quakes": quakes(c), "military": military(c), "positioning": positioning(c)}
        if time.time() >= _blocked["until"]:
            jobs = {"prediction": predictions(c), **jobs}
        else:
            out["status"]["prediction"] = {"ok": None, "detail": BLOCKED_NOTE}
        res = await asyncio.gather(*jobs.values(), return_exceptions=True)
    for name, r in zip(jobs, res):
        if isinstance(r, Unreachable):
            out["status"][name] = {"ok": None, "detail": str(r)}
            continue
        if isinstance(r, Exception):
            out["status"][name] = {"ok": False, "detail": str(r)[:160]}
            continue
        its, rows = r
        out["items"] += its
        out["layers"][name] = rows
        out["status"][name] = {"ok": True, "detail": f"{len(rows)} readings, {len(its)} alerts"}
    _cache["all"] = (time.time(), out)
    return out

