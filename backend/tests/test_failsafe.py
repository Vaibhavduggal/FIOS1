"""Missing or stale market data must block trades, never let them through."""
import asyncio
from datetime import datetime, timedelta, timezone

from app.signals import market, rules

IST = timezone(timedelta(hours=5, minutes=30))


def _res(last: datetime, n: int, start=15.0):
    ts = [int((last - timedelta(days=n - 1 - i)).timestamp()) for i in range(n)]
    return {"timestamp": ts, "indicators": {"quote": [{"close": [start + (i % 7) * 0.3 for i in range(n)]}]}}


def _ctx(monkeypatch, vix_last, nifty_last, now):
    async def fake_chart(client, symbol, rng, interval, ttl):
        return _res(vix_last, 300) if symbol == "^INDIAVIX" else _res(nifty_last, 60, 25000.0)
    monkeypatch.setattr(market, "_chart", fake_chart)
    return asyncio.run(market.context(now))


def test_fresh_data_gives_a_reading(monkeypatch):
    now = datetime(2026, 12, 14, 8, 50, tzinfo=IST)
    c = _ctx(monkeypatch, datetime(2026, 12, 11, 15, 30, tzinfo=IST), datetime(2026, 12, 11, 15, 30, tzinfo=IST), now)
    assert c["session"] == "2026-12-14" and c["vix_pct"] is not None and c["nifty_tr5"] is not None


def test_stale_feeds_give_no_reading(monkeypatch):
    now = datetime(2026, 12, 14, 8, 50, tzinfo=IST)
    week_old = datetime(2026, 12, 4, 15, 30, tzinfo=IST)
    c = _ctx(monkeypatch, week_old, week_old, now)
    assert c.get("vix_pct") is None and c.get("nifty_tr5") is None and c["vix_date"] == "2026-12-04"


def test_rules_block_without_fear_or_trend_reading():
    f = {"net": -0.6, "stale": 0.0, "sigma_d": 0.02, "velocity": 5, "vix_pct": None, "nifty_tr5": 0.0}
    chk = rules.check("SELL", 1, f)
    assert not chk["tradable"] and any("VIX reading unavailable" in b for b in chk["blocked_by"])
    ok = rules.check("SELL", 1, {**f, "vix_pct": 0.4})
    r = ok["rule"] or {}
    if r.get("tr5_max") is not None or r.get("trend"):
        bad = rules.check("SELL", 1, {**f, "vix_pct": 0.4, "nifty_tr5": None})
        assert any("trend unavailable" in b for b in bad["blocked_by"])
