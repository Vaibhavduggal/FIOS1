"""
Physical-world signals from satellites and sensors (all free, no keys), the way World Monitor
cross-checks news against what is physically happening:

  chokepoints  IMF PortWatch daily vessel transits (satellite AIS) for Hormuz, Bab el-Mandeb,
               Suez, Malacca, Cape of Good Hope: tanker traffic vs its own 90-day norm.
               A drop = oil supply / shipping disruption -> crude up, Middle East escalation.
  thermal      NASA FIRMS VIIRS fire detections (Suomi-NPP / NOAA-20 / NOAA-21) around key
               refineries and oil terminals in India and the Gulf: a spike over the site's own
               recent baseline = possible fire / strike / outage (company-negative for Indian
               refiners, crude-up for Gulf export sites).
  disasters    GDACS orange/red alerts (cyclones, floods, earthquakes, drought) touching India
               or the Gulf.
  weather      Open-Meteo (satellite + model) heat over north India (power demand) and rainfall
               over the monsoon belt vs a normal level.

Each finding becomes an Item with explicit driver hits (source "satellite"), so it feeds the
same event engine as news. Satellites measure physical supply, not prices: prices still come
from the market feeds; these are leading evidence that a price move may follow.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import math
import os
import statistics
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.signals.sources import Item

logger = logging.getLogger("fios.signals.physical")
UA = {"User-Agent": "FIOS/1.0 (market research)"}
_cache: dict[str, tuple[float, object]] = {}

PORTWATCH = ("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/Daily_Chokepoints_Data/"
             "FeatureServer/0/query")
# chokepoint id -> (name, lat, lng, hits when tanker traffic drops)
CHOKEPOINTS = {
    "chokepoint6": ("Strait of Hormuz", 26.6, 56.3, [("crude_oil", 1), ("natural_gas", 1), ("middle_east", 1)]),
    "chokepoint4": ("Bab el-Mandeb Strait", 12.6, 43.4, [("middle_east", 1), ("crude_oil", 1)]),
    "chokepoint1": ("Suez Canal", 30.5, 32.3, [("middle_east", 1)]),
    "chokepoint5": ("Malacca Strait", 2.5, 101.4, [("crude_oil", 1)]),
}
FIRMS = "https://firms.modaps.eosdis.nasa.gov/data/active_fire/{sat}/csv/{prefix}_{region}_7d.csv"
# Suomi NPP stopped publishing (its files are header-only since late 2026): NOAA-20 and NOAA-21 carry VIIRS now
FIRMS_SATS = [("noaa-20-viirs-c2", "J1_VIIRS_C2"), ("noaa-21-viirs-c2", "J2_VIIRS_C2")]
FIRMS_REGIONS = ["South_Asia", "Russia_Asia"]  # Russia_Asia covers the Gulf / Middle East
# site -> (lat, lng, radius km, hits on an unusual fire spike)
SITES = {
    "Jamnagar refinery (Reliance)": (22.35, 69.85, 12, [("company:RELIANCE", -1)]),
    "Vadinar refinery (Nayara)": (22.40, 69.70, 8, [("crude_oil", 1)]),
    "Mumbai refineries (BPCL/HPCL)": (19.00, 72.89, 6, [("company:BPCL", -1), ("company:HINDPETRO", -1)]),
    "Kochi refinery (BPCL)": (9.97, 76.36, 6, [("company:BPCL", -1)]),
    "Panipat refinery (IOC)": (29.47, 76.88, 8, [("company:IOC", -1)]),
    "Paradip refinery (IOC)": (20.27, 86.65, 8, [("company:IOC", -1)]),
    "Visakhapatnam refinery (HPCL)": (17.69, 83.27, 6, [("company:HINDPETRO", -1)]),
    "Mangalore refinery (MRPL)": (12.99, 74.83, 6, [("crude_oil", 1)]),
    "Abqaiq processing (Saudi Aramco)": (25.94, 49.68, 12, [("crude_oil", 1), ("middle_east", 1)]),
    "Ras Tanura terminal (Saudi)": (26.64, 50.16, 12, [("crude_oil", 1), ("middle_east", 1)]),
    "Kharg Island terminal (Iran)": (29.24, 50.32, 10, [("crude_oil", 1), ("middle_east", 1)]),
    "Fujairah oil hub (UAE)": (25.17, 56.36, 10, [("crude_oil", 1), ("middle_east", 1)]),
    "Ruwais refinery (UAE)": (24.11, 52.73, 10, [("crude_oil", 1)]),
    "Basra oil terminals (Iraq)": (29.70, 48.80, 15, [("crude_oil", 1)]),
    "Ras Laffan LNG (Qatar)": (25.92, 51.55, 10, [("natural_gas", 1), ("middle_east", 1)]),
}
GDACS = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
GDACS_COUNTRIES = {"India", "Bangladesh", "Sri Lanka", "Pakistan", "Nepal", "Myanmar", "Oman", "United Arab Emirates",
                   "Saudi Arabia", "Iran", "Qatar", "Kuwait", "Iraq", "Taiwan"}
OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
HEAT_CITIES = {"Delhi": (28.61, 77.21), "Lucknow": (26.85, 80.95), "Jaipur": (26.91, 75.79), "Nagpur": (21.15, 79.09)}
MONSOON_BELT = {"Maharashtra": (19.7, 75.7), "Madhya Pradesh": (23.2, 77.4), "Uttar Pradesh": (26.8, 80.9),
                "Karnataka": (15.3, 75.7), "Gujarat": (22.3, 72.6)}


def _cached(key: str, ttl: float):
    hit = _cache.get(key)
    return hit[1] if hit and time.time() - hit[0] < ttl else None


def _km(lat1, lng1, lat2, lng2) -> float:
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lng2 - lng1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def _item(title: str, hits: list[tuple[str, int]], lat=None, lng=None, strength=0.8, url="", published=None,
          kind="satellite", detail: dict | None = None) -> Item:
    return Item(source="satellite", title=title, url=url, published=published or datetime.now(timezone.utc),
                publisher=kind, domain=kind, lat=lat, lng=lng, credibility=0.9, india=True,
                extra={"hits": [(d, s, strength) for d, s in hits], "physical": detail or {}})


# ───────────────────────── chokepoints (PortWatch) ─────────────────────────

async def chokepoint_series(client: httpx.AsyncClient, portid: str, days: int = 400) -> list[tuple[str, int, int]]:
    """[(date, n_tanker, n_total)] oldest first."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    params = {"where": f"portid='{portid}' AND date >= DATE '{since}'", "outFields": "date,n_tanker,n_total",
              "orderByFields": "date ASC", "resultRecordCount": 2000, "f": "json"}
    r = await client.get(PORTWATCH, params=params)
    r.raise_for_status()
    return [(f["attributes"]["date"], int(f["attributes"]["n_tanker"] or 0), int(f["attributes"]["n_total"] or 0))
            for f in r.json().get("features", [])]


def chokepoint_anomaly(series: list[tuple[str, int, int]]) -> dict | None:
    """7-day average tanker transits vs (a) the previous 90 days' median - a *fresh* disruption -
    and (b) the same week a year earlier - how far from normal the strait is overall."""
    if len(series) < 60:
        return None
    tank = [t for _, t, _ in series]
    last7 = statistics.mean(tank[-7:])
    base = statistics.median(tank[-97:-7])
    out = {"date": series[-1][0], "last7": round(last7, 1), "base90": base,
           "change": round(last7 / base - 1, 3) if base >= 5 else None}
    if len(tank) >= 372:
        ya = statistics.mean(tank[-372:-358])
        out["year_ago"] = round(ya, 1)
        out["yoy"] = round(last7 / ya - 1, 3) if ya >= 5 else None
    return out


async def chokepoints(client: httpx.AsyncClient) -> tuple[list[Item], list[dict]]:
    items, rows = [], []
    for pid, (name, lat, lng, hits) in CHOKEPOINTS.items():
        try:
            a = chokepoint_anomaly(await chokepoint_series(client, pid, 400))
        except Exception as e:  # noqa: BLE001
            logger.warning("PortWatch %s failed: %s", name, str(e) or type(e).__name__)
            continue
        if not a:
            continue
        rows.append({"name": name, "lat": lat, "lng": lng, **a})
        if a["change"] is not None and a["change"] <= -0.25:  # fresh drop: a quarter below its 90-day norm
            pub = datetime.fromisoformat(a["date"]).replace(tzinfo=timezone.utc) + timedelta(hours=20)
            items.append(_item(
                f"Satellite ship tracking: {name} tanker transits down {abs(a['change']):.0%} "
                f"(7-day avg {a['last7']:.0f}/day vs norm {a['base90']:.0f}) - supply disruption",
                hits, lat, lng, strength=min(1.0, 0.6 + abs(a["change"])), kind="IMF PortWatch",
                url="https://portwatch.imf.org/", published=min(pub, datetime.now(timezone.utc)), detail=a))
    return items, rows


# ───────────────────────── thermal (NASA FIRMS) ─────────────────────────

async def firms_points(client: httpx.AsyncClient) -> list[dict]:
    """All fire detections of the last 7 days over South Asia and the Gulf, every satellite at once."""
    async def one(sat: str, prefix: str, region: str) -> list[dict]:
        try:
            r = await client.get(FIRMS.format(sat=sat, prefix=prefix, region=region))
            r.raise_for_status()
        except Exception as e:  # noqa: BLE001
            logger.warning("FIRMS %s %s failed: %s", sat, region, str(e) or type(e).__name__)
            return []
        rows = []
        for row in csv.DictReader(io.StringIO(r.text)):
            try:
                rows.append({"lat": float(row["latitude"]), "lng": float(row["longitude"]),
                             "date": row["acq_date"], "time": row["acq_time"], "frp": float(row["frp"] or 0),
                             "conf": row.get("confidence", "")})
            except (KeyError, ValueError):
                continue
        if not rows:
            logger.warning("FIRMS %s %s: file has no detections", sat, region)
        return rows

    parts = await asyncio.gather(*(one(sat, prefix, region) for sat, prefix in FIRMS_SATS for region in FIRMS_REGIONS))
    return [p for part in parts for p in part]


def thermal_anomalies(pts: list[dict], now: datetime | None = None) -> list[dict]:
    """Per site: detections in the last 24h vs the site's daily average over the 6 days before.
    Refineries flare every day, so only a jump over the site's own baseline counts."""
    now = now or datetime.now(timezone.utc)
    out = []
    for site, (lat, lng, rad, hits) in SITES.items():
        near = [p for p in pts if abs(p["lat"] - lat) < 0.3 and abs(p["lng"] - lng) < 0.3
                and _km(lat, lng, p["lat"], p["lng"]) <= rad]
        recent, older = [], []
        for p in near:
            t = datetime.strptime(f"{p['date']} {p['time'].zfill(4)}", "%Y-%m-%d %H%M").replace(tzinfo=timezone.utc)
            (recent if now - t <= timedelta(hours=24) else older).append(p)
        base = len(older) / 6.0
        frp = sum(p["frp"] for p in recent)
        base_frp = sum(p["frp"] for p in older) / 6.0
        spike = len(recent) >= 4 and len(recent) >= 3 * max(base, 1.0) and frp >= 2 * max(base_frp, 10)
        out.append({"site": site, "lat": lat, "lng": lng, "last24h": len(recent), "daily_base": round(base, 1),
                    "frp_24h": round(frp, 1), "frp_base": round(base_frp, 1), "spike": spike, "hits": hits})
    return out


async def thermal(client: httpx.AsyncClient) -> tuple[list[Item], list[dict]]:
    pts = await firms_points(client)
    if not pts:
        raise RuntimeError("no fire detections downloaded from NASA FIRMS")
    rows = thermal_anomalies(pts)
    items = [_item(f"Satellite heat spike at {r['site']}: {r['last24h']} fire detections in 24h vs "
                   f"{r['daily_base']}/day normal (FRP {r['frp_24h']:.0f} MW) - possible fire / outage",
                   r["hits"], r["lat"], r["lng"], strength=0.75, kind="NASA FIRMS",
                   url="https://firms.modaps.eosdis.nasa.gov/map/", detail=r)
             for r in rows if r["spike"]]
    return items, [{k: v for k, v in r.items() if k != "hits"} for r in rows]


# ───────────────────────── disasters (GDACS) ─────────────────────────

async def disasters(client: httpx.AsyncClient) -> tuple[list[Item], list[dict]]:
    since = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%d")
    r = await client.get(GDACS, params={"eventlist": "TC;FL;EQ;DR;VO", "alertlevel": "Orange;Red", "fromdate": since})
    r.raise_for_status()
    items, rows = [], []
    for f in r.json().get("features", []):
        p = f.get("properties", {})
        countries = {c.get("countryname") for c in p.get("affectedcountries", []) or []} | {p.get("country")}
        hit_c = countries & GDACS_COUNTRIES
        if not hit_c:
            continue
        lng, lat = (f.get("geometry", {}).get("coordinates") or [None, None])[:2]
        et, lvl = p.get("eventtype"), p.get("alertlevel")
        row = {"type": et, "level": lvl, "name": p.get("name") or p.get("eventname"), "countries": sorted(hit_c),
               "lat": lat, "lng": lng, "from": p.get("fromdate"), "url": (p.get("url") or {}).get("report")}
        rows.append(row)
        hits: list[tuple[str, int]] = []
        if "India" in hit_c:
            hits.append(("india_disaster", 1))
            if et == "DR":
                hits.append(("monsoon", -1))
        if hit_c & {"Oman", "United Arab Emirates", "Saudi Arabia", "Iran", "Qatar", "Kuwait", "Iraq"} and et in ("TC", "EQ"):
            hits.append(("crude_oil", 1))
        if not hits:
            continue
        items.append(_item(f"GDACS {lvl} alert: {row['name']}", hits, lat, lng,
                           strength=0.9 if lvl == "Red" else 0.7, kind="GDACS", url=row["url"] or "", detail=row))
    return items, rows


# ───────────────────────── weather (Open-Meteo) ─────────────────────────

async def weather(client: httpx.AsyncClient) -> tuple[list[Item], list[dict]]:
    items, rows = [], []
    pts = {**{f"heat:{k}": v for k, v in HEAT_CITIES.items()}, **{f"rain:{k}": v for k, v in MONSOON_BELT.items()}}
    lats = ",".join(str(v[0]) for v in pts.values())
    lngs = ",".join(str(v[1]) for v in pts.values())
    r = await client.get(OPEN_METEO, params={"latitude": lats, "longitude": lngs, "past_days": 14, "forecast_days": 3,
                                             "daily": "temperature_2m_max,precipitation_sum", "timezone": "Asia/Kolkata"})
    r.raise_for_status()
    data = r.json()
    data = data if isinstance(data, list) else [data]
    heat_cities, month = [], datetime.now(timezone.utc).month
    rain7 = []
    for (key, (lat, lng)), d in zip(pts.items(), data):
        daily = d.get("daily", {})
        tmax = [t for t in daily.get("temperature_2m_max", []) if t is not None]
        rain = [x for x in daily.get("precipitation_sum", []) if x is not None]
        kind, name = key.split(":", 1)
        if kind == "heat" and tmax:
            hot = max(tmax[-5:])
            rows.append({"type": "heat", "place": name, "tmax_next": round(hot, 1), "lat": lat, "lng": lng})
            if hot >= 44:
                heat_cities.append(f"{name} {hot:.0f}°C")
        if kind == "rain" and len(rain) >= 14:
            r7 = sum(rain[-10:-3])
            rows.append({"type": "rain", "place": name, "rain_7d_mm": round(r7, 1), "lat": lat, "lng": lng})
            rain7.append(r7)
    if len(heat_cities) >= 2:
        items.append(_item(f"Satellite/model weather: heatwave over north India ({', '.join(heat_cities)}) - "
                           "power demand up", [("heatwave", 1)], 28.6, 77.2, strength=0.75, kind="Open-Meteo"))
    if 6 <= month <= 9 and rain7:  # monsoon season: weekly belt rainfall well below / above a normal ~45mm
        avg = statistics.mean(rain7)
        if avg < 15:
            items.append(_item(f"Monsoon belt rainfall weak: {avg:.0f} mm average over 7 days across central India",
                               [("monsoon", -1)], 21.0, 77.0, strength=0.7, kind="Open-Meteo"))
        elif avg > 90:
            items.append(_item(f"Monsoon belt rainfall strong: {avg:.0f} mm average over 7 days",
                               [("monsoon", 1)], 21.0, 77.0, strength=0.6, kind="Open-Meteo"))
    return items, rows


# ───────────────────────── all ─────────────────────────

FEED_SEC = 12.0  # on Vercel (60 s per request); locally GDACS alone can take ~25 s, so local runs allow 40 s


def _feed_sec() -> float:
    return FEED_SEC if os.getenv("SIGNALS_SERVERLESS") == "1" else 40.0


async def fetch_all() -> dict:
    """Run every physical feed (cached ~30 min). Returns {"items": [...], "layers": {...}, "status": {...}}."""
    hit = _cached("all", 1800)
    if hit:
        return hit  # type: ignore[return-value]
    out: dict = {"items": [], "layers": {}, "status": {}}
    async with httpx.AsyncClient(timeout=30, headers=UA, follow_redirects=True) as c:
        jobs = {"chokepoints": chokepoints(c), "thermal": thermal(c), "disasters": disasters(c), "weather": weather(c)}
        # each feed has its own time limit: one slow source drops itself, not the other three
        res = await asyncio.gather(*(asyncio.wait_for(j, _feed_sec()) for j in jobs.values()), return_exceptions=True)
    for name, r in zip(jobs, res):
        if isinstance(r, BaseException):
            out["status"][name] = {"ok": False, "detail": (str(r) or type(r).__name__)[:160]}
            continue
        its, rows = r
        out["items"] += its
        out["layers"][name] = rows
        out["status"][name] = {"ok": True, "detail": f"{len(rows)} readings, {len(its)} alerts"}
    if any(v.get("ok") for v in out["status"].values()):
        _cache["all"] = (time.time(), out)  # an all-failed round is retried on the next refresh, not kept 30 min
    return out


# ───────────────────────── oil flows by port (PortWatch, satellite AIS) ─────────────────────────
# Daily tanker export / import volumes (metric tonnes) estimated by IMF PortWatch from satellite
# ship tracking. This is the free stand-in for "counting oil from space": it measures barrels
# actually leaving the big export terminals and arriving at Indian refineries.

PORTS_URL = ("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/Daily_Ports_Data/"
             "FeatureServer/0/query")
OIL_PORTS: dict[str, tuple[str, str, list[str]]] = {
    # group: (label, field, [portid, ...])
    "gulf_inside": ("Gulf exports inside Hormuz (Ras Tanura, Juaymah, Basra, Kharg, Ahmadi, Jebel Dhanna)",
                    "export_tanker", ["port1091", "port526", "port20", "port2479", "port2164", "port743", "port2236"]),
    "gulf_bypass": ("Gulf exports bypassing Hormuz (Yanbu, Fujairah)", "export_tanker", ["port1408", "port570", "port362"]),
    "qatar_lng": ("Qatar LNG exports (Ras Laffan)", "export_tanker", ["port1090"]),
    "russia": ("Russian exports (Novorossiysk, Primorsk, Ust-Luga)", "export_tanker", ["port833", "port1020", "port1095"]),
    "us": ("US Gulf Coast exports (Houston, Corpus Christi)", "export_tanker", ["port481", "port264"]),
    "india_imports": ("Indian tanker imports (Sikka, Paradip, Mumbai, Kochi, Mangalore, Vizag, Chennai)",
                      "import_tanker", ["port1199", "port883", "port776", "port583", "port811", "port1367", "port235"]),
}
SUPPLY_GROUPS = ("gulf_inside", "gulf_bypass", "russia", "us")


async def oil_flow_series(client: httpx.AsyncClient, since: str) -> dict[str, dict[str, float]]:
    """{group: {date: tonnes}} summed over the group's ports, from `since` (YYYY-MM-DD)."""
    sem = asyncio.Semaphore(6)

    async def one(pid: str, field: str):
        async with sem:
            rows, offset = [], 0
            while True:
                r = await client.get(PORTS_URL, params={
                    "where": f"portid='{pid}' AND date >= DATE '{since}'", "outFields": f"date,{field}",
                    "orderByFields": "date ASC", "resultOffset": offset, "resultRecordCount": 2000, "f": "json"})
                r.raise_for_status()
                feats = r.json().get("features", [])
                rows += [(f["attributes"]["date"], float(f["attributes"][field] or 0)) for f in feats]
                if len(feats) < 2000:
                    return rows
                offset += 2000

    out: dict[str, dict[str, float]] = {}
    for g, (_, field, pids) in OIL_PORTS.items():
        res = await asyncio.gather(*[one(p, field) for p in pids], return_exceptions=True)
        s: dict[str, float] = {}
        for rs in res:
            if isinstance(rs, Exception):
                logger.warning("PortWatch port %s failed: %s", g, rs)
                continue
            for d, v in rs:
                d = d if isinstance(d, str) else datetime.fromtimestamp(d / 1000, timezone.utc).strftime("%Y-%m-%d")
                s[d] = s.get(d, 0.0) + v
        out[g] = s
    return out


def flow_index(series: dict[str, dict[str, float]], asof: str | None = None) -> dict:
    """Per group, using data up to `asof`: 7-day average vs the prior 90-day average (fresh change)
    and vs the same fortnight a year earlier. Plus a combined world supply index."""
    out: dict = {}
    tot: dict[str, float] = {}
    for g, s in series.items():
        days = sorted(d for d in s if asof is None or d <= asof)
        if len(days) < 100:
            continue
        v = [s[d] for d in days]
        last7, base = statistics.mean(v[-7:]), statistics.mean(v[-97:-7])
        row = {"label": OIL_PORTS[g][0], "date": days[-1], "last7_t": round(last7), "base90_t": round(base),
               "change": round(last7 / base - 1, 3) if base > 1000 else None}
        if len(v) >= 372:
            ya = statistics.mean(v[-372:-358])
            row["year_ago_t"] = round(ya)
            row["yoy"] = round(last7 / ya - 1, 3) if ya > 1000 else None
        out[g] = row
        if g in SUPPLY_GROUPS:
            for d in days:
                tot[d] = tot.get(d, 0.0) + s[d]
    if len(tot) >= 100:
        days = sorted(tot)
        v = [tot[d] for d in days]
        last7, base = statistics.mean(v[-7:]), statistics.mean(v[-97:-7])
        out["world_supply"] = {"label": "Tracked crude/product exports (Gulf + Russia + US)", "date": days[-1],
                               "last7_t": round(last7), "base90_t": round(base), "change": round(last7 / base - 1, 3)}
    return out


async def oil_flows() -> dict:
    hit = _cached("oil_flows", 6 * 3600)
    if hit:
        return hit  # type: ignore[return-value]
    since = (datetime.now(timezone.utc) - timedelta(days=420)).strftime("%Y-%m-%d")
    async with httpx.AsyncClient(timeout=40, headers=UA, follow_redirects=True) as c:
        idx = flow_index(await oil_flow_series(c, since))
    _cache["oil_flows"] = (time.time(), idx)
    return idx
