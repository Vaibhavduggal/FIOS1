"""Forward-test ledger: recording window, locking, scoring like the backtest."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.signals import ledger

IST = timezone(timedelta(hours=5, minutes=30))


def _pb(tickers):
    return {"trades": [{"ticker": t, "name": t, "action": "SELL", "horizon_days": 1, "signal": {"net": -0.6},
                        "rank": {"position": i + 1}, "features": {"velocity": 0.3},
                        "plan": {"stop_pct": 2.0, "target_pct": 3.0}, "price": 100.0,
                        "drivers": ["x"], "headlines": ["h"]} for i, t in enumerate(tickers)],
            "watch": [{"ticker": t} for t in tickers]}


@pytest.fixture(autouse=True)
def local_store(tmp_path, monkeypatch):
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    monkeypatch.setattr(ledger, "LOCAL_DIR", tmp_path)
    ledger._mem.clear()
    ledger._last_write.clear()
    ledger._list_cache.clear()


def test_window():
    assert ledger.session_window(datetime(2026, 12, 11, 8, 30, tzinfo=IST)) == "preopen"
    assert ledger.session_window(datetime(2026, 12, 11, 9, 40, tzinfo=IST)) == "late"
    assert ledger.session_window(datetime(2026, 12, 11, 12, 0, tzinfo=IST)) is None
    assert ledger.session_window(datetime(2026, 12, 12, 8, 30, tzinfo=IST)) is None  # Saturday


def test_preopen_updates_then_locks():
    run = asyncio.run
    r1 = run(ledger.maybe_record(_pb(["A"]), datetime(2026, 12, 11, 8, 10, tzinfo=IST)))
    r2 = run(ledger.maybe_record(_pb(["A", "B"]), datetime(2026, 12, 11, 9, 0, tzinfo=IST)))
    r3 = run(ledger.maybe_record(_pb(["C"]), datetime(2026, 12, 11, 9, 30, tzinfo=IST)))
    assert r1["when"] == "preopen" and [t["ticker"] for t in r2["trades"]] == ["A", "B"]
    assert r3 is None  # a pre-open plan exists: the late look never overwrites it
    ledger._mem.clear()
    saved = run(ledger._get("ledger/2026-12-11.json"))
    assert [t["ticker"] for t in saved["trades"]] == ["A", "B"]


def test_late_record_when_no_preopen_then_locked():
    run = asyncio.run
    r = run(ledger.maybe_record(_pb(["A"]), datetime(2026, 12, 14, 9, 40, tzinfo=IST)))
    assert r["when"] == "late" and r["locked"]
    assert run(ledger.maybe_record(_pb(["B"]), datetime(2026, 12, 14, 9, 50, tzinfo=IST))) is None


def test_score_short_open_to_close():
    t = ledger._entry_from(_pb(["A"]))[0]
    s = ledger.score_trade(t, [100, 101, 96, 97], [20000, 20100, 19900, 20000])
    assert s["pnl_pct"] == pytest.approx(3.0 - ledger.COST_PCT)
    assert s["vs_nifty_pct"] == pytest.approx(3.0 - ledger.COST_PCT)
    assert s["win"] and s["target_touched"] and not s["stop_touched"]
    assert ledger.score_trade(t, None, None)["status"] == "pending"


def test_unchanged_plan_is_not_rewritten():
    run = asyncio.run
    assert run(ledger.maybe_record(_pb(["A"]), datetime(2026, 12, 15, 8, 5, tzinfo=IST)))
    moved = _pb(["A"])
    moved["trades"][0]["price"] = 101.0  # price drift alone is not a new plan
    assert run(ledger.maybe_record(moved, datetime(2026, 12, 15, 8, 40, tzinfo=IST))) is None
    # a changed plan within 15 minutes of the last write waits; later it is written
    assert run(ledger.maybe_record(_pb(["A", "B"]), datetime(2026, 12, 15, 8, 10, tzinfo=IST))) is None
    assert run(ledger.maybe_record(_pb(["A", "B"]), datetime(2026, 12, 15, 8, 30, tzinfo=IST)))


def test_equity_grows_with_closed_trades(monkeypatch):
    async def fake_history(days=60):
        return {"summary": {"pnl_rs": 1234.5}}
    monkeypatch.setattr(ledger, "history", fake_history)
    monkeypatch.setattr(ledger, "_equity_cache", None)
    e = asyncio.run(ledger.equity(15000))
    assert e == {"start": 15000.0, "realised_pnl": 1234.5, "equity": 16234.5}


def test_rupee_pnl_uses_recorded_quantity():
    t = {**ledger._entry_from(_pb(["A"]))[0], "qty": 30}
    s = ledger.score_trade(t, [100, 101, 96, 97], None)
    assert s["pnl_rs"] == round(30 * 100 * (3.0 - ledger.COST_PCT) / 100, 1)
