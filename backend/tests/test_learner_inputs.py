"""The self-learning book's 'pre' input must be built the way its training data was (scripts/bt_run.py)."""
import math
from datetime import datetime, timedelta, timezone

from app.signals.playbook import pre_from_closes

IST = timezone(timedelta(hours=5, minutes=30))
CLOSES = {"2026-12-09": [0, 0, 0, 100.0], "2026-12-10": [0, 0, 0, 104.0], "2026-12-11": [0, 0, 0, 98.0],
          "2026-12-14": [0, 0, 0, 90.0]}  # a bar dated on the session itself is not known before its open


def test_news_during_a_session_counts_from_the_close_before_it():
    # news Thu 10 Dec 11:00: last close at or before it is Wed 9 Dec (100); last close before Mon 14 Dec is 98
    pre = pre_from_closes(CLOSES, datetime(2026, 12, 10, 11, 0, tzinfo=IST), "2026-12-14", -1, 0.02)
    assert pre == round(-1 * math.log(98 / 100) / 0.02, 3)  # a short: the fall since the news is positive


def test_news_after_the_last_close_is_zero():
    pre = pre_from_closes(CLOSES, datetime(2026, 12, 12, 14, 30, tzinfo=IST), "2026-12-14", -1, 0.02)
    assert pre == 0.0


def test_missing_history_gives_none():
    assert pre_from_closes(CLOSES, datetime(2026, 12, 1, 9, 0, tzinfo=IST), "2026-12-14", -1, 0.02) is None
    assert pre_from_closes({}, datetime(2026, 12, 10, tzinfo=IST), "2026-12-14", -1, 0.02) is None
