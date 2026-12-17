from datetime import datetime

from app.signals import health

MAC_SCHED_NO_REPEAT = """Scheduled power events:
 [0]  wake at 12/15/2026 12:47:02 by 'com.apple.alarm.user-invisible'
"""
MAC_SCHED_REPEAT = """Repeating power events:
  wakepoweron at 8:14AM weekdays only
Scheduled power events:
 [0]  wake at 12/15/2026 12:47:02 by 'com.apple.alarm'
"""


def test_only_a_repeating_wake_counts():
    assert not health.wake_set(MAC_SCHED_NO_REPEAT)
    assert health.wake_set(MAC_SCHED_REPEAT)


def test_problems():
    now = datetime(2026, 12, 15, 10, 0, tzinfo=health.IST)
    late = {"locked": True, "recorded_at": "09:05"}
    p = health.problems({"wake_set": False, "battery": True}, late, now)
    assert [x["level"] for x in p] == ["fail", "warn", "warn"] and "pmset" in p[0]["text"]
    assert health.problems({"wake_set": True, "battery": False}, {"locked": True, "recorded_at": "08:45"}, now) == []
    assert health.problems(None, None, now) == []


def test_late_lock_wording_matches_the_pre_open_window():
    now = datetime(2026, 12, 17, 10, 0, tzinfo=health.IST)
    say = lambda at: health.problems(None, {"locked": True, "recorded_at": at}, now)[0]["text"]  # noqa: E731
    assert "before NSE's pre-open order window opens" in say("08:58")
    assert "closes at 09:08" in say("09:05")
    assert "was missed" in say("09:13")
