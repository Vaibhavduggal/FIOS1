"""Live trading rules for a small account: regime filters, order sizing, tradability, timing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.signals import jev, market, playbook, rules
from app.signals.universe import intraday_block

IST = timezone(timedelta(hours=5, minutes=30))


def test_sell_rule_skips_nervous_markets():
    r = rules.config()["calls"]["SELL 1D"]["rule"]
    assert r["vix"] is not None and r["ngap"] is not None
    ok = rules.check("SELL", 1, {"net": -0.6, "vix_pct": 0.4, "nifty_gap": 0.001})
    assert ok["tradable"], ok["blocked_by"]
    hi_vix = rules.check("SELL", 1, {"net": -0.6, "vix_pct": 0.9, "nifty_gap": 0.0})
    assert not hi_vix["tradable"] and any("VIX" in b for b in hi_vix["blocked_by"])
    gap_up = rules.check("SELL", 1, {"net": -0.6, "vix_pct": 0.4, "nifty_gap": 0.006})
    assert not gap_up["tradable"] and any("Nifty opened" in b for b in gap_up["blocked_by"])
    pre = rules.check("SELL", 1, {"net": -0.6, "vix_pct": 0.4})
    assert pre["tradable"] and "pre-open" in pre["open_condition"]["text"]


def test_session_cutoff_excludes_todays_bar_until_close():
    assert market._session_cutoff(datetime(2026, 12, 11, 10, 0, tzinfo=IST)) == "2026-12-11"   # in session
    assert market._session_cutoff(datetime(2026, 12, 10, 18, 0, tzinfo=IST)) == "2026-12-11"   # evening: plan next
    assert market._session_cutoff(datetime(2026, 12, 11, 8, 0, tzinfo=IST)) == "2026-12-11"    # pre-open


def _t(tk, px):
    return {"ticker": tk, "action": "SELL", "horizon_days": 1, "price": px, "plan": {"stop_pct": 3.0}}


def test_capital_plan_for_15k(monkeypatch):
    monkeypatch.setenv("FIOS_CAPITAL", "15000")
    monkeypatch.setenv("FIOS_LEVERAGE", "3")
    trades = [_t("A", 500.0), _t("B", 128000.0), _t("C", 2000.0)]
    p = playbook.capital_plan(trades)
    assert p["per_trade"] == 15000
    a, b, c = p["orders"]
    assert a["qty"] == 30 and a["stop_price"] == 515.0 and a["max_loss_rs"] == 450
    assert b["qty"] == 0 and "skip" in b
    assert c["qty"] == 7 and p["exposure"] == 30 * 500 + 7 * 2000


def test_untradable_stocks_blocked():
    assert intraday_block("SPICEJET")
    assert intraday_block("ABC", 12.0)
    assert intraday_block("RELIANCE", 1300.0) is None


def test_jev_mode_defaults_to_tested_mode(monkeypatch):
    monkeypatch.delenv("JEV_MODE", raising=False)
    assert jev._mode(None) == rules.config().get("jev_mode")
    monkeypatch.setenv("JEV_MODE", "filter")
    assert jev._mode(None) == "filter"
