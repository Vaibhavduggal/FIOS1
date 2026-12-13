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
    # 5-minute bars go back 60 days, so a PC that was off for weeks still fills its gaps
    got5 = await minutes.collect("5m", "60d")
    logger.info("evening jobs: %s pool days scored, minute bars saved for %s (5m: %s)",
                n, got.get("saved"), got5.get("saved"))


async def step(now: datetime, state: dict) -> list[str]:
    """Run whatever is due at `now`. state persists between calls. Returns the jobs that ran."""
    t = now.astimezone(IST)
    day = t.strftime("%Y-%m-%d")
    ran: list[str] = []
    if not state.get("started"):
        state["started"] = True
        try:
            await _evening()  # catch up: score missed days, save minute bars Yahoo still has
            ran.append("catch-up")
        except Exception as e:  # noqa: BLE001
            logger.warning("catch-up failed: %s", e or type(e).__name__)
    win = ledger.session_window(now)
    if win:
        if win == "preopen":
            every = EVERY["preopen"]
        else:
            every = EVERY["late"] if await ledger.locked_today(now) else EVERY["unlocked"]
        if now.timestamp() - state.get("record_at", 0) >= every:
            state["record_at"] = now.timestamp()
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
            logger.error("autopilot step failed: %s", e or type(e).__name__, exc_info=True)
        await asyncio.sleep(60)
