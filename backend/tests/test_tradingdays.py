from datetime import datetime, timedelta, timezone

from app.signals import ledger, market, playbook, tradingdays
from app.signals.runner import market_status

IST = timezone(timedelta(hours=5, minutes=30))


def test_holidays_shut_the_session():
    republic = datetime(2027, 1, 26, 9, 0, tzinfo=IST)  # a Tuesday
    assert not tradingdays.is_trading_day(republic)
    assert ledger.session_window(republic) is None  # no plan is recorded or scored
    s = market_status(datetime(2027, 1, 26, 11, 0, tzinfo=IST))
    assert not s["open"] and s["label"] == "HOLIDAY" and s["holiday"] == "Republic Day"
    assert market_status(datetime(2027, 1, 27, 11, 0, tzinfo=IST))["open"]


def test_next_session_skips_christmas_and_the_weekend():
    thu_evening = datetime(2026, 12, 24, 18, 0, tzinfo=IST)
    assert playbook.next_session(thu_evening) == "Mon 28 Dec 2026"
    assert market._session_cutoff(thu_evening) == "2026-12-28"
    assert playbook.next_session(datetime(2027, 1, 25, 18, 0, tzinfo=IST)) == "Wed 27 Jan 2027"


def test_year_end_rolls_into_january():
    assert playbook.next_session(datetime(2026, 12, 31, 16, 0, tzinfo=IST)) == "Fri 01 Jan 2027"
    assert market._session_cutoff(datetime(2027, 1, 2, 10, 0, tzinfo=IST)) == "2027-01-04"


def test_env_holidays(monkeypatch):
    monkeypatch.setenv("FIOS_HOLIDAYS", "2027-03-22:Holi, junk, 2027-03-10")
    assert tradingdays.holiday("2027-03-22") == "Holi"
    assert tradingdays.holiday("2027-03-10") == "NSE holiday"
    assert not tradingdays.is_trading_day("2027-03-22")


def test_live_check_marks_an_unlisted_holiday(monkeypatch):
    monkeypatch.setattr(tradingdays, "_seen_closed", set())
    day = datetime(2027, 3, 22, 10, 0, tzinfo=IST)
    yesterday_close = datetime(2027, 3, 19, 15, 30, tzinfo=IST).timestamp()
    tradingdays.check_live(yesterday_close, datetime(2027, 3, 22, 9, 20, tzinfo=IST))  # too early to tell
    assert tradingdays.is_trading_day(day)
    tradingdays.check_live(day.timestamp(), day)  # Nifty printed today: open
    assert tradingdays.is_trading_day(day)
    tradingdays.check_live(yesterday_close, day)
    assert not tradingdays.is_trading_day(day) and not market_status(day)["open"]
