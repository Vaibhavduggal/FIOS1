"""Minute-bar archive: day split in IST, finished-session check, path parsing."""
from datetime import datetime, timezone

from app.signals import minutes


def test_split_days_ist_and_drops_gaps():
    # 2026-12-11 03:45 UTC = 09:15 IST; second bar has a missing price
    res = {"timestamp": [1796960700, 1796960760, 1796960820],
           "indicators": {"quote": [{"open": [10, None, 11], "high": [10.5, 1, 11.2], "low": [9.9, 1, 10.9],
                                     "close": [10.2, 1, 11.0], "volume": [100, 5, None]}]}}
    d = minutes.split_days(res)
    assert list(d) == ["2026-12-11"]
    assert d["2026-12-11"] == [["09:15", 10, 10.5, 9.9, 10.2, 100], ["09:17", 11, 11.2, 10.9, 11.0, 0]]


def test_finished():
    at = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)   # 15:30 IST
    assert minutes.finished("2026-12-10", at) and not minutes.finished("2026-12-11", at)
    assert minutes.finished("2026-12-11", datetime(2026, 12, 11, 10, 6, tzinfo=timezone.utc))


def test_days_from_paths():
    assert minutes._days(["minutes/1m/2026-12-10.json.gz", "minutes_1m_2026-12-11.json.gz", "x/other.json"]) == [
        "2026-12-10", "2026-12-11"]
