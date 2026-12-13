"""Local autopilot: the cron jobs on the computer's clock, plus catch-up on start."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.signals import autopilot, ledger

IST = timezone(timedelta(hours=5, minutes=30))


@pytest.fixture
def jobs(monkeypatch):
    calls: list[str] = []
    locked = {"v": False}

    async def rec():
        calls.append("record")

    async def eve():
        calls.append("evening")

    async def is_locked(now=None):
        return locked["v"]

    monkeypatch.setattr(autopilot, "_record", rec)
    monkeypatch.setattr(autopilot, "_evening", eve)
    monkeypatch.setattr(ledger, "locked_today", is_locked)
    return calls, locked


def at(h, m, day=14):  # Mon 14 Dec 2026, a trading day
    return datetime(2026, 12, day, h, m, tzinfo=IST)


def test_start_catches_up_then_records_and_locks_on_time(jobs):
    calls, locked = jobs
    st: dict = {}
    run = asyncio.run
    assert run(autopilot.step(at(7, 30), st)) == ["catch-up"]  # computer woke before the window: catch up only
    assert run(autopilot.step(at(8, 0), st)) == ["record"]
    assert run(autopilot.step(at(8, 3), st)) == []             # provisional list: every 5 minutes
    assert run(autopilot.step(at(8, 5), st)) == ["record"]
    assert run(autopilot.step(at(8, 45), st)) == ["record"]    # lock at 08:45, not when a cron gets round to it
    locked["v"] = True
    assert run(autopilot.step(at(8, 46), st)) == []
    assert run(autopilot.step(at(9, 0), st)) == ["record"]     # then every 15 min for post-lock learning calls
    assert run(autopilot.step(at(16, 44), st)) == []
    assert run(autopilot.step(at(16, 45), st)) == ["evening"]
    assert run(autopilot.step(at(17, 30), st)) == []           # once a day
    assert calls.count("evening") == 2                          # start-up catch-up + the evening


def test_unlocked_after_the_open_retries_every_minute(jobs):
    calls, _ = jobs
    st = {"started": True}
    run = asyncio.run
    assert run(autopilot.step(at(9, 20), st)) == ["record"]  # woke late: rebuild as of 08:45 (ledger decides)
    assert run(autopilot.step(at(9, 21), st)) == ["record"]  # record failed (no lock yet): try again next minute


def test_weekend_and_holiday_do_nothing(jobs):
    calls, _ = jobs
    st = {"started": True}
    assert asyncio.run(autopilot.step(at(9, 0, day=12), st)) == []   # Saturday
    assert asyncio.run(autopilot.step(at(17, 0, day=25), st)) == []  # Christmas, NSE shut
    assert calls == []
