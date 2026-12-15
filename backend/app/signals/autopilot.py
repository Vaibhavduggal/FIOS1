"""Local mode: the jobs Vercel's crons used to run, on this computer's clock, plus catch-up after it was off.

Every minute it checks what is due:
- 08:00-08:45 IST (trading days): record the provisional list every 5 minutes.
- from 08:45: lock the day's list on the first check (the cron could fire up to 44 minutes late; this is on time
  whenever the computer is on). If FIOS starts after 09:15, the list is rebuilt as it stood at 08:45.
- until 15:30: every 15 minutes, note new SELL calls for the learning pool.
- after 16:45: score the day (learning pool) and save the day's minute bars.
- on start: score every day not yet scored and save any minute bars Yahoo still has (it keeps 1-minute bars
  about a week), so a computer that was asleep or off loses no scoring and no archive.

Nothing here can recover a day on which the computer was off through the 08:45-15:30 window: that day has no
forward-test record. Those days are not rebuilt afterwards, so the record stays a real forward test.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.signals import ledger, minutes, pool, tradingdays

IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger("fios.autopilot")

EVENING = (16, 45)
EVERY = {"preopen": 300, "unlocked": 60, "late": 900}


async def _record() -> None:
    from app.signals.router import ledger_record_route  # the same code path as the cron
    await ledger_record_route()


async def _evening() -> None:
    n = await pool.settle()
    got = await minutes.collect("1m", "8d")
    # 5-minute bars go back 60 days, so a PC that was off for weeks still fills its gaps (the long download
    # only when days are missing: with the last week saved, 5 days is enough)
    have5 = minutes._days(await ledger._list("minutes/5m/"))
    recent = (datetime.now(IST) - timedelta(days=8)).strftime("%Y-%m-%d")
    got5 = await minutes.collect("5m", "5d" if any(d >= recent for d in have5) and len(have5) >= 40 else "60d")
    logger.info("evening jobs: %s pool days scored, minute bars saved for %s (5m: %s)",
                n, got.get("saved"), got5.get("saved"))
    try:  # commodity forecasts: score the ones that are due, write down today's
        from app.signals import commodlearn
        from app.signals.runner import get_runner
        cm = await asyncio.wait_for(commodlearn.daily(get_runner().outlook), timeout=120)
        logger.info("commodity check: %s scored, %s recorded", cm["settled"], cm["recorded"])
    except Exception as e:  # noqa: BLE001
        logger.warning("commodity check failed: %s", str(e) or type(e).__name__)


async def _catch_up() -> None:
    try:
        await _evening()  # score missed days, save minute bars Yahoo still has
        logger.info("autopilot: catch-up done")
    except Exception as e:  # noqa: BLE001
        logger.warning("catch-up failed: %s", str(e) or type(e).__name__)


def _snapshot_ready() -> bool:
    """The signal loop has finished a refresh since this start: never record from an empty board."""
    from app.signals.runner import get_runner
    return bool(get_runner().snapshot.get("generated_at"))


async def _ready_for_lock(now: datetime) -> None:
    """Right before the list locks: let Jev finish the key headlines (trades need 80% judged), then refresh
    the board, so a burst of news just before 08:45 can't lock an empty list."""
    from app.signals import jev
    from app.signals.runner import get_runner
    if not jev.enabled():
        return
    r = get_runner()
    try:
        if jev._bg is not None and not jev._bg.done():
            await asyncio.wait_for(asyncio.shield(jev._bg), timeout=60)
        await asyncio.wait_for(jev.judge_pending(r.store.recent_items(36), now), timeout=60)
    except asyncio.TimeoutError:
        logger.warning("Jev still judging at the lock; locking with what it has")
    except Exception as e:  # noqa: BLE001
        logger.warning("Jev top-up before the lock: %s", str(e) or type(e).__name__)
    await r.cycle()


async def step(now: datetime, state: dict) -> list[str]:
    """Run whatever is due at `now`. state persists between calls. Returns the jobs that ran."""
    t = now.astimezone(IST)
    day = t.strftime("%Y-%m-%d")
    ran: list[str] = []
    if not state.get("started"):
        state["started"] = True
        # in the background: on a start at 08:40 the lock must not wait for 60 days of bar downloads
        state["catch_up"] = asyncio.create_task(_catch_up())
        ran.append("catch-up")
    win = ledger.session_window(now)
    if win and not _snapshot_ready():
        return ran + ["waiting for the first refresh"]
    if win:
        locked = await ledger.locked_today(now)
        if win == "preopen":
            every = EVERY["preopen"]
        else:
            every = EVERY["late"] if locked else EVERY["unlocked"]
        if now.timestamp() - state.get("record_at", 0) >= every:
            state["record_at"] = now.timestamp()
            if win != "preopen" and not locked:
                await _ready_for_lock(now)
            await _record()
            ran.append("record")
    if tradingdays.is_trading_day(t) and (t.hour, t.minute) >= EVENING and state.get("evening") != day:
        state["evening"] = day
        await _evening()
        ran.append("evening")
    return ran


async def run_forever() -> None:
    state: dict = {}
    await asyncio.sleep(20)  # let the first signal sweep start
    while True:
        try:
            ran = await step(datetime.now(timezone.utc), state)
            if ran:
                logger.info("autopilot: %s", ", ".join(ran))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.error("autopilot step failed: %s", str(e) or type(e).__name__, exc_info=True)
        await asyncio.sleep(60)
