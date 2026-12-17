"""Minute-bar archive: Yahoo keeps 1-minute bars for only ~7 days and 5-minute bars for ~60 days, so FIOS
saves them every day, to test minute-level ideas later (the first minutes after the open, reaction to news).

One gzip JSON per session in the private Blob store: minutes/<interval>/<YYYY-MM-DD>.json.gz =
{"day", "interval", "symbols": {yahoo symbol: [[HH:MM IST, open, high, low, close, volume], ...]}}
for every FIOS stock, Nifty 50 and India VIX. Only finished sessions are saved (a day is complete after
15:35 IST); a day already saved is skipped, and each run looks back several days, so a missed run is caught
up by the next one. Called by the daily cron after the close (GET /api/signals/minutes/collect).
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import re
from datetime import datetime, timedelta, timezone


from app.signals import ledger, market
from app.signals.universe import STOCK_BY_TICKER

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
EXTRA = ("^NSEI", "^INDIAVIX")
RANGES = {"1m": ("5d", "8d"), "5m": ("5d", "60d")}


_DAY = re.compile(r"(\d{4}-\d{2}-\d{2})\.json\.gz$")


def _days(paths: list[str]) -> list[str]:
    return sorted({m.group(1) for p in paths if (m := _DAY.search(p))})


def symbols() -> list[str]:
    return sorted({s.yahoo for s in STOCK_BY_TICKER.values()}) + list(EXTRA)


def split_days(res: dict) -> dict[str, list[list]]:
    """Yahoo chart result -> {day: [[HH:MM, o, h, l, c, v], ...]} in IST, rows with a missing price dropped."""
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    out: dict[str, list[list]] = {}
    for i, ts in enumerate(res.get("timestamp") or []):
        try:
            row = [q[k][i] for k in ("open", "high", "low", "close")]
            v = (q.get("volume") or [None] * (i + 1))[i]
        except (KeyError, IndexError):
            continue
        if None in row:
            continue
        t = datetime.fromtimestamp(ts, IST)
        out.setdefault(t.strftime("%Y-%m-%d"), []).append(
            [t.strftime("%H:%M")] + [round(float(x), 2) for x in row] + [int(v or 0)])
    return out


async def _put_gz(path: str, data: dict) -> None:
    await ledger.put_bytes(path, gzip.compress(json.dumps(data, separators=(",", ":")).encode()), "application/gzip")


def finished(day: str, now: datetime | None = None) -> bool:
    now = (now or datetime.now(timezone.utc)).astimezone(IST)
    return day < now.strftime("%Y-%m-%d") or (day == now.strftime("%Y-%m-%d") and (now.hour, now.minute) >= (15, 35))


async def collect(interval: str = "1m", rng: str | None = None, now: datetime | None = None) -> dict:
    if interval not in RANGES:
        raise ValueError("interval must be 1m or 5m")
    rng = rng if rng in RANGES[interval] else RANGES[interval][0]
    prefix = f"minutes/{interval}/"
    have = set(_days(await ledger._list(prefix)))
    by_day: dict[str, dict[str, list]] = {}
    failed = []
    async with market._client() as client:
        async def one(sym):
            res = await market._chart(client, sym, rng, interval, 60)
            if not res:
                failed.append(sym)
                return
            for d, rows in split_days(res).items():
                by_day.setdefault(d, {})[sym] = rows

        await asyncio.gather(*[one(s) for s in symbols()], return_exceptions=True)
    saved = []
    for d in sorted(by_day):
        if d in have or not finished(d, now) or len(by_day[d]) < 0.8 * len(symbols()):
            continue
        await _put_gz(f"{prefix}{d}.json.gz", {"day": d, "interval": interval, "symbols": by_day[d]})
        _exit_miss.pop(d, None)
        saved.append(d)
    if saved:
        ledger._list_cache.pop(prefix, None)
    return {"interval": interval, "range": rng, "saved": saved, "already_had": sorted(have)[-10:],
            "days_in_store": len(have) + len(saved), "symbols": len(symbols()), "failed": failed[:20],
            "storage": ledger.storage()}


async def status() -> dict:
    out = {}
    for iv in RANGES:
        days = _days(await ledger._list(f"minutes/{iv}/"))
        out[iv] = {"days": len(days), "first": days[0] if days else None, "last": days[-1] if days else None}
    return out


# ───────────────────────── reading back: the real 15:15 exit ─────────────────────────

EXIT_AT = "15:15"
_exit_cache: dict[str, dict] = {}
_exit_miss: dict[str, float] = {}


def exit_prices(day_data: dict, at: str = EXIT_AT) -> dict[str, dict]:
    """{yahoo symbol: {"exit": price at `at`, "high", "low" from the open to `at`, "open", "close"}} from one
    saved session. The exit is the open of the `at` bar (the order to buy back goes in then), else the last
    close before it. "open"/"close" (the first bar's open, the last bar's close) stand in for Yahoo's daily bar,
    which it sometimes drops days after the session."""
    out = {}
    for sym, rows in (day_data.get("symbols") or {}).items():
        before = [r for r in rows if "09:15" <= r[0] < at]
        if not before:
            continue
        at_bar = next((r for r in rows if r[0] == at), None)
        session = [r for r in rows if "09:15" <= r[0] <= "15:30"]
        out[sym] = {"exit": at_bar[1] if at_bar else before[-1][4],
                    "high": max(r[2] for r in before), "low": min(r[3] for r in before),
                    "open": before[0][1], "close": session[-1][4]}
    return out


async def exits(day: str) -> dict[str, dict]:
    """exit_prices() of a saved session (1-minute bars, else 5-minute), {} if the day is not saved. A saved
    day never changes, so it is read once; a missing one is asked again later (the evening job saves it)."""
    import time

    if day in _exit_cache:
        return _exit_cache[day]
    if time.time() - _exit_miss.get(day, 0) < 3600:
        return {}
    for iv in ("1m", "5m"):
        try:
            raw = await ledger.get_bytes(f"minutes/{iv}/{day}.json.gz")
        except Exception:  # noqa: BLE001
            raw = None
        if raw:
            try:
                got = exit_prices(json.loads(gzip.decompress(raw)))
            except Exception as e:  # noqa: BLE001
                logger.warning("minute bars %s/%s unreadable: %s", iv, day, str(e) or type(e).__name__)
                continue
            if got:
                _exit_cache[day] = got
                return got
    _exit_miss[day] = time.time()
    return {}
