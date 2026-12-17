"""Problems that cost trades, shown as a red banner on the dashboard so nobody has to remember to run
`run_fios.py --check`: the Mac has no weekday wake time (it sleeps through 08:45 and the list locks late or
not at all), it is on battery, or today's list was locked late.

The wake check reads `pmset -g sched` (macOS only, no password needed to read). It is cached, so the
dashboard polling it costs nothing."""
from __future__ import annotations

import platform
import subprocess
import time
from datetime import datetime, timezone

from app.signals import ledger, tradingdays

IST = ledger.IST
LATE = (8, 50)  # the lock is due at 08:45: later than this means the Mac was asleep or FIOS was off
PREOPEN_END = (9, 8)  # NSE's pre-open order entry closes at 09:08
_cache: dict = {"at": 0.0, "mac": None}


def wake_set(sched: str) -> bool:
    """Only a repeating weekday wake counts (macOS also lists its own one-off wakes)."""
    s = sched.lower()
    if "repeating power events:" not in s:
        return False
    return "wake" in s.split("repeating power events:")[1].split("scheduled power events:")[0]


def _mac() -> dict | None:
    if platform.system() != "Darwin":
        return None
    if time.time() - _cache["at"] < 600 and _cache["mac"] is not None:
        return _cache["mac"]
    try:
        sched = subprocess.run(["pmset", "-g", "sched"], capture_output=True, text=True, timeout=5).stdout
        batt = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return None
    _cache.update(at=time.time(), mac={"wake_set": wake_set(sched), "battery": "Battery Power" in batt})
    return _cache["mac"]


def problems(mac: dict | None, today_rec: dict | None, now: datetime) -> list[dict]:
    t = now.astimezone(IST)
    out = []
    if mac and not mac["wake_set"]:
        out.append({"level": "fail", "text": "This Mac is not set to wake itself on weekdays, so it can sleep through "
                    "08:45 and lock the list late. Run once in Terminal: sudo pmset repeat wakeorpoweron MTWRF 08:14:00"})
    if mac and mac["battery"]:
        out.append({"level": "warn", "text": "On battery: plug in the charger and keep the lid open overnight, or macOS "
                    "sleeps and FIOS misses the 08:45 lock."})
    if today_rec and tradingdays.is_trading_day(t):
        at = today_rec.get("recorded_at") or ""
        hm = tuple(int(x) for x in at.split(":")[:2]) if at else None
        if today_rec.get("locked") and hm and hm > LATE:
            if hm > PREOPEN_END:
                say = ("NSE's pre-open order window (09:00-09:08) was missed: orders placed now fill after the open, "
                       "not at it, which is not what was tested")
            elif hm >= (9, 0):
                say = "it came out during NSE's pre-open order window, which closes at 09:08: only minutes to place orders"
            else:
                say = "still before NSE's pre-open order window opens at 09:00, so the orders could be placed on time"
            out.append({"level": "warn", "text": f"Today's list was locked late, at {at} (the Mac was asleep or FIOS "
                        f"was off): {say}."})
    return out


async def check(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(IST).strftime("%Y-%m-%d")
    try:
        rec = ledger._mem.get(day) or await ledger._get(f"ledger/{day}.json")
    except Exception:  # noqa: BLE001
        rec = None
    return {"problems": problems(_mac(), rec, now)}
