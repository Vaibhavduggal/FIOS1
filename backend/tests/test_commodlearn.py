"""Commodity forecast checker: records once a day, scores after 5 / 20 futures bars, explains misses,
and the challenger only takes over on a better live record. Never touches the outlook that feeds stocks."""

import asyncio
from datetime import datetime, timezone

import pytest

from app.signals import commodlearn as cl, ledger


@pytest.fixture(autouse=True)
def _iso(monkeypatch, tmp_path):
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    monkeypatch.setattr(ledger, "LOCAL_DIR", tmp_path)
    cl._fits.clear()


def _outlook(p5=0.6, p20=0.4, news=0.5, momentum=-0.3):
    o = lambda p: {"p_up": p, "call": "UP" if p >= 0.55 else "DOWN" if p <= 0.45 else "FLAT", "proven": False}  # noqa: E731
    return {"commodities": [{"id": "GOLD", "name": "Gold", "price": 100.0,
                             "features": {"news": news, "momentum": momentum, "macro": 0.0, "physical": 0.0,
                                          "why": [{"label": "Middle East conflict: escalation", "push": 0.4}]},
                             "jev": {"up5": 0.7, "up20": 0.5}, "outlook": {"5": o(p5), "20": o(p20)}}]}


def _bars(days_closes):
    async def fake(key, rng):
        return {d: [c, c, c, c] for d, c in days_closes}
    return fake


def test_records_once_a_day_then_scores_after_five_bars(monkeypatch):
    days = [("2026-12-14", 100.0)]
    monkeypatch.setattr(cl, "_bars", _bars(days))
    now = datetime(2026, 12, 14, 11, 0, tzinfo=timezone.utc)
    r1 = asyncio.run(cl.daily(_outlook(), now))
    r2 = asyncio.run(cl.daily(_outlook(), now))
    assert r1 == {"settled": 0, "recorded": 1} and r2["recorded"] == 0
    # five more futures bars: gold fell 3% -> the UP week call was wrong, news pointed the wrong way
    days += [("2026-12-15", 99.0), ("2026-12-16", 98.0), ("2026-12-17", 98.5), ("2026-12-18", 97.5), ("2026-12-21", 97.0)]
    r3 = asyncio.run(cl.daily(None, now))
    assert r3["settled"] == 1  # 5-day settled, 20-day still waiting
    fc = asyncio.run(cl.load())["forecasts"][0]
    s = fc["settled"]["5"]
    assert s["hit"] is False and s["ret"] == pytest.approx(-0.03)
    assert "news" in s["wrong"] and "momentum" in s["right"] and "jev" in s["wrong"]
    assert "wrong" in s["text"] and "Middle East" in s["text"]
    assert "20" not in fc["settled"]


def test_flat_calls_are_not_counted_as_hits_or_misses():
    fc = {"name": "Gold", "feats": {"news": 0, "momentum": 0, "macro": 0, "physical": 0}, "jev": {},
          "h": {"5": {"p": 0.5, "call": "FLAT"}}}
    s = cl.score(fc, "5", 0.02)
    assert s["hit"] is None and s["brier"] == pytest.approx(0.25)


def test_challenger_needs_a_better_live_record_to_take_over():
    rows = [{"brier": 0.25, "hit": True, "brier_ch": 0.20, "hit_ch": True} for _ in range(cl.PROMOTE_MIN - 1)]
    assert not cl.promoted(rows)  # not enough forecasts yet
    assert cl.promoted(rows + [rows[0]])
    worse = [{"brier": 0.22, "hit": True, "brier_ch": 0.23, "hit_ch": True} for _ in range(60)]
    assert not cl.promoted(worse)


def test_challenger_learns_from_last_years_rows():
    b = cl.challenger("GOLD", "5", {"forecasts": []}, "2026-12-14")
    assert b is not None and len(b) == 6
    assert 0.2 <= cl.prob(b, cl.xvec({"news": 0.5}, 0.6)) <= 0.8


def test_view_keeps_the_outlook_that_feeds_stocks_unchanged(monkeypatch):
    out = _outlook()
    before = {k: dict(v) for k, v in out["commodities"][0]["outlook"].items()}
    shown = asyncio.run(cl.view(out))
    c = shown["commodities"][0]
    assert c["outlook"] == before and out["commodities"][0].get("check") is None
    assert set(c["check"]) == {"5", "20"} and c["check"]["5"]["shown"] == "outlook"
