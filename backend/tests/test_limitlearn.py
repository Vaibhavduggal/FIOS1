"""The self-learning SELL 1D limit-order model (app.signals.limitlearn) and its live wiring."""
import math

import numpy as np
from sklearn.linear_model import Ridge

from app.signals import ledger, limitlearn as LL, playbook, pool


def test_running_sums_ridge_equals_sklearn():
    rng = np.random.default_rng(1)
    X = rng.normal(size=(400, 6)) * [1, 2, 0.5, 3, 1, 0.1] + [0, 1, 2, 3, 4, 5]
    y = X @ [0.3, -0.2, 0.1, 0.0, 0.05, 1.0] + rng.normal(size=400) * 0.1
    s = LL.Sums(6)
    for a, b in zip(X, y):
        s.add(a, b)
    mu, sd = X.mean(0), X.std(0) + 1e-9
    ref = Ridge(alpha=30.0).fit((X - mu) / sd, y)
    assert np.allclose(s.fit(30.0).predict(X), ref.predict((X - mu) / sd), atol=1e-9)
    # the shipped sums round-trip and fit
    m, info = LL.model_from([])
    assert info["shipped_calls"] > 5000 and info["live_calls"] == 0 and m.n == info["calls"]


def _raw(**kw):
    r = {"vix_pct": 0.4, "nifty_tr5": 0.0, "nifty_tr20": 0.0, "net": -0.5, "vel": 0.2, "jev": 0.6, "sig": 0.02,
         "pre": 0.0, "age": 10, "nev": 2, "pub": 5, "lint": 1.0, "sector": "Energy", "driver": "crude_oil", "pc": 100.0}
    r.update(kw)
    return r


def test_limit_price_is_the_break_even_open_and_rounds_up():
    m, _ = LL.model_from([])
    sectors = LL.shipped()["sectors"]
    p0, g = LL.limit_gap(m, LL.vector(_raw(), sectors), 0.0, 0.02)
    if g is not None:
        # above the limit the model expects a profit, just below it does not
        x = np.array(LL.vector(_raw(), sectors), float)
        x_hi, x_lo = x.copy(), x.copy()
        x_hi[LL.PRE_IDX] = max(-5, min(5, 0.0 - (g + 0.001) / 0.02))
        x_lo[LL.PRE_IDX] = max(-5, min(5, 0.0 - (g - 0.001) / 0.02))
        assert m.predict(x_hi)[0] > 0
        if g > LL.GRID[0] + 1e-9:
            assert m.predict(x_lo)[0] <= 0
    assert LL.tick_up(101.01) == 101.05 and LL.tick_up(101.05) == 101.05


def _row(t, action="SELL", h=1, hard=None, **raw):
    return {"ticker": t, "action": action, "horizon_days": h, "tradable": False, "blocked_by": ["rule"],
            "hard_blocked_by": hard or [], "learn": _raw(**raw) if action.endswith("SELL") and h == 1 else None,
            "signal": {"net": -0.5}, "features": {}, "price": 100.0, "plan": {"stop_pct": 2.5}}


class _Const:
    """A model that likes every short at any open (to test the selection mechanics)."""
    def __init__(self, v):
        self.v = v

    def predict(self, X):
        X = np.atleast_2d(X)
        return np.full(len(X), self.v[0]) + 0 * X[:, 0]


def test_choose_takes_the_top_5_and_respects_hard_blocks():
    rows = [_row(f"S{i}", vel=0.1 * i) for i in range(8)] + [_row("HB", hard=["Jev is off"]), _row("B", action="BUY")]
    m, info = LL.model_from([])
    LL.choose(rows, m, info)
    sells = [r for r in rows if r["action"] == "SELL" and r["ticker"] != "HB"]
    tr = [r for r in sells if r["tradable"]]
    assert len(tr) <= 5
    for r in tr:
        assert r["limit"]["price"] > 0 and r["blocked_by"] == [] and r["open_condition"] is None
    hb = next(r for r in rows if r["ticker"] == "HB")
    assert not hb["tradable"] and hb["blocked_by"] == ["Jev is off"]
    b = next(r for r in rows if r["ticker"] == "B")
    assert b["blocked_by"] == ["rule"]  # BUY calls are not the model's business
    # a model that expects a profit everywhere: 5 trades, limits at "any open"
    rows2 = [_row(f"S{i}") for i in range(7)]
    LL.choose(rows2, _Const([0.01]), info)
    t2 = [r for r in rows2 if r["tradable"]]
    assert len(t2) == 5 and all(r["limit"]["any_open"] for r in t2)
    # and one that expects a loss everywhere: nothing
    rows3 = [_row(f"S{i}") for i in range(3)]
    LL.choose(rows3, _Const([-0.01]), info)
    assert not any(r["tradable"] for r in rows3)


def test_capital_plan_writes_limit_orders():
    t = {"ticker": "ONGC", "action": "SELL", "horizon_days": 1, "price": 250.0, "plan": {"stop_pct": 2.0},
         "limit": {"price": 252.5, "gap_pct": 1.0, "any_open": False}}
    p = playbook.capital_plan([t], 15000)
    o = p["orders"][0]
    assert o["order_type"] == "LIMIT" and o["limit_price"] == 252.5
    assert o["stop_price"] == round(252.5 * 1.02, 2)
    assert "SELL LIMIT" in p["how"]


def test_unfilled_limit_is_no_trade_and_filled_scores_from_the_open():
    t = {"ticker": "ONGC", "side": -1, "horizon_days": 1, "plan": {"stop_pct": 3.0}, "qty": 10,
         "limit_price": 252.0, "model": "learner"}
    nf = ledger.score_trade(t, [251.0, 253.0, 248.0, 249.0], None)
    assert nf["status"] == "not_filled" and "pnl_pct" not in nf
    f = ledger.score_trade(t, [253.0, 254.0, 248.0, 249.0], None)
    assert f["status"] == "closed" and f["entry"] == 253.0 and f["pnl_pct"] > 0


def test_settled_calls_feed_the_model_with_the_move_to_the_open():
    days = {"2027-01-04": {"cands": [{"t": "ONGC", "r_oc": -0.01, "o": 102.0, "pc": 100.0, "lx": _raw(pre=0.5, sig=0.02)},
                                     {"t": "ONGC", "r_oc": None, "lx": _raw()},
                                     {"t": "TCS", "r_oc": 0.01, "o": 100.0, "pc": 100.0}]},
            "2027-02-01": {"cands": [{"t": "ONGC", "r_oc": -0.01, "o": 100.0, "pc": 100.0, "lx": _raw()}]}}
    rows = pool._learn_rows(days, "2026-12-31", "2027-02-01")
    assert len(rows) == 1
    raw, r = rows[0]
    # opened 2% up: a short's move-so-far falls by log(1.02)/0.02 sigma
    assert abs(raw["pre"] - (0.5 - math.log(1.02) / 0.02)) < 1e-9 and r == -0.01
    m, info = LL.model_from(rows)
    assert info["live_calls"] == 1 and info["calls"] == info["shipped_calls"] + 1


def test_limit_day_has_no_nifty_gap_skip():
    from datetime import datetime
    pb = {"context": {"nifty_gap": 0.01, "nifty_prev_close": 24000}, "capital_plan": {"orders": [
        {"ticker": "ONGC", "side": "SELL", "qty": 10, "order_type": "LIMIT", "limit_price": 252.0}]}, "all_calls": []}
    t = datetime(2027, 1, 5, 9, 2, tzinfo=playbook.IST)
    d = playbook.today_decision(pb, {"state": "final", "orders": pb["capital_plan"]["orders"]}, t)
    assert d["state"] == "trade" and "SELL LIMIT" in d["headline"] and not d.get("skip_if_nifty_above")
