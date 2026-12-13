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

    async def ready(now):
        calls.append("ready")

    monkeypatch.setattr(autopilot, "_record", rec)
    monkeypatch.setattr(autopilot, "_evening", eve)
    monkeypatch.setattr(autopilot, "_ready_for_lock", ready)
    monkeypatch.setattr(autopilot, "_snapshot_ready", lambda: True)
    monkeypatch.setattr(ledger, "locked_today", is_locked)
    return calls, locked


def step(now, st):
    """One autopilot step, letting a start-up catch-up (a background task) finish too."""
    async def go():
        ran = await autopilot.step(now, st)
        if st.get("catch_up") is not None:
            await st.pop("catch_up")
        return ran
    return asyncio.run(go())


def at(h, m, day=14):  # Mon 14 Dec 2026, a trading day
    return datetime(2026, 12, day, h, m, tzinfo=IST)


def test_start_catches_up_then_records_and_locks_on_time(jobs):
    calls, locked = jobs
    st: dict = {}
    run = asyncio.run
    assert step(at(7, 30), st) == ["catch-up"]  # computer woke before the window: catch up only
    assert run(autopilot.step(at(8, 0), st)) == ["record"]
    assert run(autopilot.step(at(8, 3), st)) == []             # provisional list: every 5 minutes
    assert run(autopilot.step(at(8, 5), st)) == ["record"]
    assert run(autopilot.step(at(8, 45), st)) == ["record"]    # lock at 08:45, not when a cron gets round to it
    assert calls[-2:] == ["ready", "record"]                    # Jev finished and the board refreshed first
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


def test_start_inside_the_window_records_without_waiting_for_catch_up(jobs, monkeypatch):
    calls, _ = jobs
    slow = asyncio.Event()

    async def slow_evening():
        await slow.wait()  # 60 days of bar downloads
        calls.append("evening")

    monkeypatch.setattr(autopilot, "_evening", slow_evening)
    st: dict = {}

    async def go():
        ran = await autopilot.step(at(8, 44), st)
        slow.set()
        await st["catch_up"]
        return ran
    assert asyncio.run(go()) == ["catch-up", "record"]
    assert calls == ["record", "evening"]  # the list was recorded before the catch-up finished


def test_no_record_before_the_first_refresh(jobs, monkeypatch):
    calls, _ = jobs
    monkeypatch.setattr(autopilot, "_snapshot_ready", lambda: False)
    st = {"started": True}
    assert asyncio.run(autopilot.step(at(8, 46), st)) == ["waiting for the first refresh"]
    assert calls == []  # an empty board is never locked
    monkeypatch.setattr(autopilot, "_snapshot_ready", lambda: True)
    assert asyncio.run(autopilot.step(at(8, 47), st)) == ["record"]
