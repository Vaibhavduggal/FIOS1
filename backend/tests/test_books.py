"""SELL 1D two-book split (old rule + self-learning model), 2x default, month stop, per-book kill switch."""
import asyncio
from datetime import datetime

from app.signals import ledger, playbook

IST = playbook.IST


def _row(tk, rule_on, learner_on, px=100.0):
    r = {"ticker": tk, "name": tk, "action": "SELL", "horizon_days": 1, "price": px, "plan": {"stop_pct": 2.0},
         "signal": {"net": -0.4}, "drivers": ["x"], "headlines": ["h"], "features": {},
         "tradable": learner_on, "blocked_by": [] if learner_on else ["learner ranked #7 (only its top 5 a day are traded)"],
         "rule_book": {"on": rule_on, "blocked_by": [] if rule_on else ["VIX too high"], "rank": {"position": 1},
                       "open_condition": {"nifty_max_gap_pct": 0.3} if rule_on else None}}
    if learner_on:
        r["limit"] = {"price": 101.05, "gap_pct": 1.0, "any_open": False}
        r["rank"] = {"by": "learner", "position": 1}
    return r


def test_merge_books():
    rows = [_row("A", True, False), _row("B", False, True), _row("C", True, True), _row("D", False, False)]
    playbook._merge_books(rows)
    a, b, c, d = rows
    assert a["books"] == ["rule"] and a["tradable"] and a["blocked_by"] == [] and a["open_condition"]
    assert b["books"] == ["learner"] and b["tradable"]
    assert c["books"] == ["rule", "learner"] and c["tradable"] and c["rank"]["by"] == "learner"
    assert d["books"] == [] and not d["tradable"] and any("old rule: VIX" in x for x in d["blocked_by"])


def test_capital_plan_splits_money_between_books(monkeypatch):
    monkeypatch.delenv("FIOS_LEVERAGE", raising=False)
    monkeypatch.delenv("FIOS_RULE_SHARE", raising=False)
    rows = [_row("A", True, False), _row("B", False, True), _row("C", True, True)]
    playbook._merge_books(rows)
    p = playbook.capital_plan(rows, 15000)
    assert p["leverage"] == 2.0  # new default
    # 15,000 x 2 x 95% = 28,500: half per book; rule book has A, C; learner book has B, C
    assert p["per_trade_by_book"] == {"rule": 7125, "learner": 7125}
    assert len(p["orders"]) == 4
    c_orders = rows[2]["orders"]
    assert {o["book"] for o in c_orders} == {"rule", "learner"}
    rule_o = next(o for o in c_orders if o["book"] == "rule")
    lim_o = next(o for o in c_orders if o["book"] == "learner")
    assert "order_type" not in rule_o and lim_o["order_type"] == "LIMIT" and lim_o["limit_price"] == 101.05
    assert rule_o["qty"] == 71 and lim_o["qty"] == 71
    assert "OLD RULE" in p["how"] and "SELL LIMIT" in p["how"] and "half" in p["how"]


def test_one_book_alone_keeps_the_other_half_idle(monkeypatch):
    monkeypatch.delenv("FIOS_LEVERAGE", raising=False)
    rows = [_row("A", True, False)]
    playbook._merge_books(rows)
    p = playbook.capital_plan(rows, 15000)
    assert p["orders"][0]["qty"] == 142 and p["exposure"] == 14200  # 14,250 slice, not 28,500


def test_month_stop_and_kill_switch_make_paper_orders():
    assert playbook.paused_books({"month_pct": -5.9}) == {}
    stop = playbook.paused_books({"month_pct": -6.0})
    assert set(stop) == {"rule", "learner"} and "month stop" in stop["rule"]
    k = playbook.paused_books({"month_pct": 1.0, "kill": {"rule": {"on": True, "wins": 7, "trades": 20},
                                                         "learner": {"on": False, "wins": 11, "trades": 20}}})
    assert set(k) == {"rule"} and "7 of" in k["rule"]
    rows = [_row("A", True, False), _row("B", False, True)]
    playbook._merge_books(rows)
    p = playbook.capital_plan(rows, 15000, k)
    a, b = p["orders"]
    assert a["paper"] and a["skip"] and not b.get("skip")
    assert p["exposure"] == b["value"]
    # the ledger records the paper order with no quantity (scored, no rupees) and the live one with its quantity
    ents = ledger._entry_from({"trades": rows, "capital_plan": p})
    ea = next(e for e in ents if e["ticker"] == "A")
    eb = next(e for e in ents if e["ticker"] == "B")
    assert ea["paper"] and ea["qty"] == 0 and ea["book"] == "rule"
    assert eb["qty"] == b["qty"] and eb["model"] == "learner" and eb["limit_price"] == 101.05


def test_paused_day_says_why():
    pb = {"context": {}, "all_calls": [], "capital_plan": {
        "orders": [{"ticker": "A", "side": "SELL", "qty": 10, "book": "rule", "paper": True,
                    "skip": "month stop: the account is -6.5% since the 1st"}],
        "paused": {"rule": "month stop: the account is -6.5% since the 1st"}}}
    d = playbook.today_decision(pb, {}, datetime(2027, 1, 5, 9, 2, tzinfo=IST))
    assert d["state"] == "no_trade" and "month stop" in d["detail"]


def test_nifty_gap_drops_only_the_old_rule_orders():
    orders = [{"ticker": "A", "side": "SELL", "qty": 10, "book": "rule"},
              {"ticker": "B", "side": "SELL", "qty": 10, "book": "learner", "order_type": "LIMIT", "limit_price": 101.05}]
    pb = {"context": {"nifty_gap": 0.01, "nifty_prev_close": 24000}, "capital_plan": {"orders": orders}, "all_calls": []}
    d = playbook.today_decision(pb, {"state": "final", "orders": orders}, datetime(2027, 1, 5, 9, 2, tzinfo=IST))
    if d.get("rule_skipped"):  # only when the current rule has a Nifty-gap limit below +1%
        assert [o["ticker"] for o in d["orders"]] == ["B"] and d["state"] == "trade"
    # before the open: both books, with the Nifty check naming the old rule's orders
    pb["context"] = {"nifty_prev_close": 24000}
    d = playbook.today_decision(pb, {"state": "final", "orders": orders}, datetime(2027, 1, 5, 9, 2, tzinfo=IST))
    assert d["state"] == "trade" and d["count"] == 2 and "1 market sell" in d["headline"]


def test_kill_switch_per_book_and_month_pnl(monkeypatch):
    month = datetime.now(IST).strftime("%Y-%m")
    tr = lambda b, win, pnl: {"status": "closed", "pnl_rs": pnl, "side": -1, "horizon_days": 1, "win": win, "book": b}  # noqa: E731

    async def fake_history(days=60):
        return {"days": [{"date": f"{month}-02", "trades": [tr("rule", False, -600.0)]},
                         {"date": "2020-01-02", "trades": [tr("learner", True, 100.0)]}],
                "summary": {"kill": {"rule": {"on": True, "wins": 5, "trades": 20}}}}
    monkeypatch.setattr(ledger, "history", fake_history)
    monkeypatch.setattr(ledger, "_equity_cache", None)
    monkeypatch.delenv("FIOS_CAPITAL_SINCE", raising=False)
    e = asyncio.run(ledger.equity(15000))
    assert e["month_pnl"] == -600.0 and e["month_pct"] == round(-600 / 15100 * 100, 2)
    assert e["kill"]["rule"]["on"]
    assert ledger.book_of({"model": "learner"}) == "learner" and ledger.book_of({}) == "rule"


def test_downtrend_half_size_leaves_the_rest_unused(monkeypatch):
    monkeypatch.delenv("FIOS_LEVERAGE", raising=False)
    monkeypatch.delenv("FIOS_RULE_SHARE", raising=False)
    rows = [_row("A", True, False), _row("B", True, False)]
    playbook._merge_books(rows)
    rows[0]["downtrend"] = True
    p = playbook.capital_plan(rows, 15000)
    a, b = rows[0]["orders"][0], rows[1]["orders"][0]
    assert p["per_trade_by_book"]["rule"] == 7125
    assert a["qty"] == 35 and a["size"] == 0.5 and "downtrend" in a["size_why"]  # half of the 7,125 slice
    assert b["qty"] == 71 and "size" not in b                                    # not given A's unused half


def test_is_downtrend():
    up = [100 + i for i in range(80)]
    down = [200 - i for i in range(80)]
    assert playbook.is_downtrend(up) is False
    assert playbook.is_downtrend(down) is True
    assert playbook.is_downtrend(down[:30]) is None
