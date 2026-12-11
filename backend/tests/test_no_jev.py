"""No Jev, no trade: the backtest's edge comes almost entirely from Jev's headline weights
(scripts/bt_smarter.py R0), so without them FIOS shows no trades and the learning pool skips the day."""

import asyncio
from datetime import datetime, timezone

from app.signals import jev, playbook, pool, rules

SELL = {"net": -0.6, "vix_pct": 0.4, "nifty_tr5": -0.01, "nifty_gap": 0.0}


def test_rule_blocks_without_jev_and_passes_with_it():
    assert rules.check("SELL", 1, {**SELL, "jev_ok": True})["tradable"]
    c = rules.check("SELL", 1, {**SELL, "jev_ok": False, "jev_why": "Jev is off"})
    assert not c["tradable"] and "Jev is off" in c["blocked_by"]
    assert rules.check("SELL", 1, SELL)["tradable"]  # backtest scripts pass no Jev state: unchanged


def test_health_thresholds(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "x")
    monkeypatch.setattr(jev, "_answers", {f"k{i}": {} for i in range(8)})
    assert jev.health([f"k{i}" for i in range(10)])["ok"]          # 8 of 10 judged: ok
    assert not jev.health([f"k{i}" for i in range(11)])["ok"]      # 8 of 11: under 80%
    assert jev.health([])["ok"]                                    # no live events: nothing to judge
    monkeypatch.delenv("TYPESAFE_API_KEY")
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    h = jev.health(["k1"])
    assert not h["ok"] and not h["on"]                             # key missing: off, no trade


def test_decision_explains_a_jev_block():
    pb = {"jev": {"on": True, "judged": 3, "wanted": 40, "ok": False}, "all_calls": [], "capital_plan": {"orders": []},
          "context": {}, "session": "Mon 14 Dec 2026"}
    d = playbook.today_decision(pb, {}, datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc))  # 09:30 IST
    assert d["state"] == "no_trade" and "Jev has judged only 3 of 40" in d["detail"]


def test_pool_keeps_no_jev_days_out_of_learning(monkeypatch):
    saved = {}

    async def put(path, rec):
        saved[path] = rec

    async def load(day):
        return None
    monkeypatch.setattr(pool.ledger, "_put", put)
    monkeypatch.setattr(pool, "_load", load)
    call = {"horizon_days": 1, "action": "SELL", "signal": {"net": -0.6}, "ticker": "SBIN", "features": {"velocity": 0.3}}
    pb = {"all_calls": [call], "context": {}, "jev": {"ok": False}}
    lock = datetime(2026, 12, 14, 3, 20, tzinfo=timezone.utc)  # 08:50 IST, final window
    asyncio.run(pool.observe(pb, now=lock))
    rec = saved["pool/2026-12-14.json"]
    assert rec["cands"] == [] and rec["no_jev"]
    saved.clear()
    asyncio.run(pool.observe({**pb, "jev": {"ok": True}}, now=lock))
    assert len(saved["pool/2026-12-14.json"]["cands"]) == 1
