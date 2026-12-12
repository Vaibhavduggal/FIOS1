"""
Market data from Yahoo Finance's public chart endpoint (free, no key).

  - live-ish quotes (NSE ~1-2 min delay) for stocks, indices and macro proxies
  - daily history -> empirical beta of each stock to each driver proxy
    ("BPCL moves -0.45% for every +1% in Brent, corr -0.38, n=245 days")
  - reaction check: how a stock actually moved since an event was first seen
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

IST_OFFSET = timedelta(hours=5, minutes=30)
logger = logging.getLogger("fios.signals.market")

HOSTS = ["https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com"]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

_cache: dict[tuple, tuple[float, object]] = {}
_sem = asyncio.Semaphore(4)
_cooldown_until = 0.0


async def _chart(client: httpx.AsyncClient, symbol: str, rng: str, interval: str, ttl: float) -> dict | None:
    global _cooldown_until
    key = (symbol, rng, interval)
    hit = _cache.get(key)
    now = time.time()
    if hit and now - hit[0] < ttl:
        return hit[1]  # type: ignore[return-value]
    if now < _cooldown_until:
        return hit[1] if hit else None  # type: ignore[return-value]
    async with _sem:
        for host in HOSTS:
            try:
                r = await client.get(
                    f"{host}/v8/finance/chart/{quote(symbol)}",
                    params={"range": rng, "interval": interval, "includePrePost": "false"},
                )
                if r.status_code == 429:
                    continue
                if r.status_code == 404:
                    return None
                r.raise_for_status()
                res = (r.json().get("chart", {}).get("result") or [None])[0]
                if res:
                    _cache[key] = (now, res)
                return res
            except Exception as e:  # noqa: BLE001
                logger.debug("yahoo %s %s failed on %s: %s", symbol, rng, host, e)
        _cooldown_until = time.time() + 60  # both hosts rate-limited: back off a minute
        logger.warning("Yahoo rate-limited; cooling down 60s")
        return hit[1] if hit else None  # type: ignore[return-value]


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20.0, headers={"User-Agent": UA, "Accept": "application/json"})


def _series(res: dict) -> list[tuple[int, float]]:
    ts = res.get("timestamp") or []
    closes = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    return [(t, c) for t, c in zip(ts, closes) if c is not None]


def _quote_from(res: dict) -> dict:
    meta = res.get("meta", {})
    price = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    ser = _series(res)
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    opens = q.get("open") or []
    day_open = next((o for o in opens if o), None)
    highs = [h for h in (q.get("high") or []) if h]
    lows = [lo for lo in (q.get("low") or []) if lo]
    if price is None and ser:
        price = ser[-1][1]
    chg = (price / prev - 1) * 100 if price and prev else None
    bar_day = (datetime.fromtimestamp(ser[-1][0], tz=timezone.utc) + IST_OFFSET).strftime("%Y-%m-%d") if ser else None
    return {
        "price": price, "prev_close": prev, "change_pct": round(chg, 2) if chg is not None else None,
        "bar_day": bar_day,
        "time": meta.get("regularMarketTime"), "currency": meta.get("currency"), "day_open": day_open,
        "day_high": max(highs) if highs else None, "day_low": min(lows) if lows else None,
        "spark": [round(c, 2) for _, c in ser[-40:]],
    }


def close_before(q: dict, session_day: str) -> float | None:
    """The close of the last session before `session_day` (the session being planned or traded).
    Yahoo's one-day chart shows the latest session that has bars: before 09:15 on a trading day, and
    after the close, that is an earlier session, and its chartPreviousClose is one session too old.
    Then the close we want is that session's own last price."""
    if q.get("bar_day") and q["bar_day"] < session_day:
        return q.get("price") or q.get("prev_close")
    return q.get("prev_close") or q.get("price")


async def quotes(symbols: list[str], ttl: float = 90) -> dict[str, dict]:
    """Quote for each Yahoo symbol (5-minute intraday, cached `ttl` seconds)."""
    async with _client() as client:
        results = await asyncio.gather(*[_chart(client, s, "1d", "5m", ttl) for s in symbols])
    return {s: _quote_from(r) for s, r in zip(symbols, results) if r}


async def move_since(symbol: str, since: datetime) -> float | None:
    """% move from the first 5-min bar at/after `since` to the latest bar (last 5 days)."""
    async with _client() as client:
        res = await _chart(client, symbol, "5d", "5m", 120)
    if not res:
        return None
    ser = _series(res)
    if not ser:
        return None
    t0 = since.timestamp()
    base = next((c for t, c in ser if t >= t0), None)
    if base is None:
        return None
    # if the event happened outside trading hours, compare from the first bar after it
    return round((ser[-1][1] / base - 1) * 100, 2)


async def daily_returns(symbol: str, rng: str = "1y") -> dict[str, float]:
    async with _client() as client:
        res = await _chart(client, symbol, rng, "1d", 12 * 3600)
    if not res:
        return {}
    ser = _series(res)
    out: dict[str, float] = {}
    for (t0, c0), (t1, c1) in zip(ser, ser[1:]):
        if c0:
            day = datetime.fromtimestamp(t1, tz=timezone.utc).strftime("%Y-%m-%d")
            out[day] = c1 / c0 - 1
    return out


def beta_stats(y: dict[str, float], x: dict[str, float], lag_days: int = 0) -> dict | None:
    """OLS beta of y on x over common dates. Returns beta, corr, n, t-stat."""
    days = sorted(set(y) & set(x))
    if len(days) < 60:
        return None
    ys = [y[d] for d in days]
    xs = [x[d] for d in days]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((a - mx) ** 2 for a in xs)
    syy = sum((b - my) ** 2 for b in ys)
    sxy = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    if sxx == 0 or syy == 0:
        return None
    beta = sxy / sxx
    corr = sxy / math.sqrt(sxx * syy)
    t = corr * math.sqrt((n - 2) / max(1e-9, 1 - corr * corr))
    return {"beta": round(beta, 3), "corr": round(corr, 3), "n": n, "t": round(t, 2)}


def shift_to_next_session(x: dict[str, float], y_days: list[str]) -> dict[str, float]:
    """Map each proxy day to the next Indian session (US close happens after NSE close)."""
    import bisect

    out: dict[str, float] = {}
    for d, v in x.items():
        i = bisect.bisect_right(y_days, d)
        if i < len(y_days):
            out.setdefault(y_days[i], v)
    return out


# Proxies that trade mostly after the Indian close: India reacts the next session.
LAGGED_PROXIES = {"^GSPC", "^IXIC", "^TNX", "DX-Y.NYB", "NG=F"}


async def compute_beta(stock_symbol: str, proxy_symbol: str) -> dict | None:
    y, x = await asyncio.gather(daily_returns(stock_symbol), daily_returns(proxy_symbol))
    if not y or not x:
        return None
    if proxy_symbol in LAGGED_PROXIES:
        x = shift_to_next_session(x, sorted(y))
    stats = beta_stats(y, x)
    if stats:
        stats["lagged"] = proxy_symbol in LAGGED_PROXIES
    return stats


def session_cutoff(now=None) -> str:
    """Date (IST) of the session being planned/traded: bars on or after it are not 'known before the
    open'. Before 15:30 on a weekday that is today; after the close it is the next session."""
    from datetime import datetime, timedelta, timezone as _tz
    ist = _tz(timedelta(hours=5, minutes=30))
    from app.signals import tradingdays
    t = (now or datetime.now(_tz.utc)).astimezone(ist)
    if tradingdays.is_trading_day(t) and (t.hour, t.minute) < (15, 30):
        return t.strftime("%Y-%m-%d")
    return tradingdays.next_trading_day(t.date(), include=False).strftime("%Y-%m-%d")


def _dated_closes(res: dict) -> list[tuple[str, float]]:
    from datetime import datetime, timedelta, timezone as _tz
    ist = _tz(timedelta(hours=5, minutes=30))
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    out = []
    for i, ts in enumerate(res.get("timestamp") or []):
        try:
            c = q["close"][i]
        except (KeyError, IndexError):
            continue
        if c:
            out.append((datetime.fromtimestamp(ts, ist).strftime("%Y-%m-%d"), float(c)))
    return out


async def context(now=None) -> dict:
    """Market regime used by the trade rules, defined exactly as in the backtest: India VIX's last
    close before the session vs the 250 closes before it, Nifty 5/20-day trend to the last close
    before the session, and (once the session has opened) Nifty's opening gap."""
    async with _client() as client:
        vix_res, nifty_res = await asyncio.gather(_chart(client, "^INDIAVIX", "2y", "1d", 3600),
                                                  _chart(client, "^NSEI", "3mo", "1d", 300))
    cut = session_cutoff(now)
    out: dict = {"session": cut}
    from datetime import date as _date, timedelta as _td
    old = (_date.fromisoformat(cut) - _td(days=5)).isoformat()  # last close older than this = stale feed
    if vix_res:
        vd = [(d, c) for d, c in _dated_closes(vix_res) if d < cut][-250:]
        v = [c for _, c in vd]
        if v:
            out["vix"], out["vix_date"] = round(v[-1], 2), vd[-1][0]
            if vd[-1][0] >= old and len(v) >= 100:  # a stale or short history is no fear reading at all
                out["vix_pct"] = round(sum(1 for x in v if x <= v[-1]) / len(v), 3)
    if nifty_res:
        nd = [(d, c) for d, c in _dated_closes(nifty_res) if d < cut]
        n = [c for _, c in nd] if nd and nd[-1][0] >= old else []
        if len(n) >= 6:
            out["nifty_tr5"] = round(n[-1] / n[-6] - 1, 4)
        if len(n) >= 21:
            out["nifty_tr20"] = round(n[-1] / n[-21] - 1, 4)
        meta = nifty_res.get("meta") or {}
        q = ((nifty_res.get("indicators") or {}).get("quote") or [{}])[0]
        stamps = nifty_res.get("timestamp") or []
        if stamps and n:
            from datetime import datetime, timedelta, timezone as _tz
            last_day = datetime.fromtimestamp(stamps[-1], _tz(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
            o = (q.get("open") or [None])[-1]
            if last_day == cut and o:
                out["nifty_open"] = round(o, 2)
                out["nifty_gap"] = round(o / n[-1] - 1, 4)
        out["nifty_prev_close"] = round(n[-1], 2) if n else meta.get("chartPreviousClose")
    return out


async def daily_ohlc(symbol: str, rng: str = "3mo") -> dict[str, list[float]]:
    """{YYYY-MM-DD (IST): [open, high, low, close]} from Yahoo daily bars (cached 30 min)."""
    from datetime import timedelta, timezone as _tz

    async with _client() as client:
        res = await _chart(client, symbol, rng, "1d", 1800)
    if not res:
        return {}
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    out = {}
    ist = _tz(timedelta(hours=5, minutes=30))
    for i, t in enumerate(res.get("timestamp") or []):
        try:
            o, h, lo, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        except (KeyError, IndexError):
            continue
        if None in (o, h, lo, c):
            continue
        out[datetime.fromtimestamp(t, ist).strftime("%Y-%m-%d")] = [o, h, lo, c]
    return out
