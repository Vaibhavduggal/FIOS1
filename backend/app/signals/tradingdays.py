"""
NSE trading calendar: weekdays the exchange is shut.

Three layers, so a missing date can never make FIOS plan or score a day the market is closed:
  1. HOLIDAYS below: NSE's official 2026 list (circular NSE/CMTR/71775) from today on, and the 2027
     holidays fixed by date. NSE publishes its 2027 circular in mid-December; the festival dates
     (Holi, Id, Diwali ...) move every year and are NOT guessed here.
  2. FIOS_HOLIDAYS (environment variable): "2027-03-22:Holi,2027-03-10:Id-ul-Fitr,..." adds dates
     without a code change. Put NSE's official 2027 list here when it is out.
  3. Live check: during the session, if the Nifty has not printed a price today by 09:30, the day is
     treated as closed (runner._poll_market calls mark_closed).
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

HOLIDAYS = {
    "2026-12-25": "Christmas",
    "2027-01-26": "Republic Day",
    "2027-03-26": "Good Friday",
    "2027-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
}
_seen_closed: set[str] = set()


def _env() -> dict[str, str]:
    out = {}
    for part in (os.getenv("FIOS_HOLIDAYS") or "").split(","):
        d, _, name = part.strip().partition(":")
        try:
            date.fromisoformat(d)
        except ValueError:
            continue
        out[d] = name.strip() or "NSE holiday"
    return out


def holidays() -> dict[str, str]:
    return {**HOLIDAYS, **_env(), **{d: "market did not open" for d in _seen_closed}}


def _iso(d) -> str:
    if isinstance(d, datetime):
        return d.astimezone(IST).strftime("%Y-%m-%d")
    return d.isoformat() if isinstance(d, date) else str(d)[:10]


def holiday(d) -> str | None:
    """The holiday's name if NSE is shut on this weekday, else None."""
    return holidays().get(_iso(d))


def is_trading_day(d) -> bool:
    if isinstance(d, datetime):
        d = d.astimezone(IST).date()
    elif isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return d.weekday() < 5 and _iso(d) not in holidays()


def next_trading_day(d: date, include: bool = True) -> date:
    d = d if include else d + timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def mark_closed(day: str) -> None:
    _seen_closed.add(day)


def check_live(nifty_time: float | None, now: datetime | None = None) -> None:
    """Nifty quote timestamp (epoch s). After 09:30 on a planned trading day, no print today = closed."""
    t = (now or datetime.now(timezone.utc)).astimezone(IST)
    if not nifty_time or (t.hour, t.minute) < (9, 30) or (t.hour, t.minute) > (15, 30) or not is_trading_day(t):
        return
    last = datetime.fromtimestamp(nifty_time, timezone.utc).astimezone(IST).date()
    if last < t.date():
        mark_closed(t.strftime("%Y-%m-%d"))
