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
    assert market.session_cutoff(datetime(2026, 12, 11, 10, 0, tzinfo=IST)) == "2026-12-11"   # in session
    assert market.session_cutoff(datetime(2026, 12, 10, 18, 0, tzinfo=IST)) == "2026-12-11"   # evening: plan next
    assert market.session_cutoff(datetime(2026, 12, 11, 8, 0, tzinfo=IST)) == "2026-12-11"    # pre-open


def _t(tk, px):
    return {"ticker": tk, "action": "SELL", "horizon_days": 1, "price": px, "plan": {"stop_pct": 3.0}}


def test_capital_plan_for_15k(monkeypatch):
    monkeypatch.setenv("FIOS_CAPITAL", "15000")
    monkeypatch.setenv("FIOS_LEVERAGE", "3")
    monkeypatch.setenv("FIOS_RULE_SHARE", "1")  # all the money on one book: the plain equal split
    trades = [_t("A", 500.0), _t("B", 128000.0), _t("C", 2000.0)]
    p = playbook.capital_plan(trades)
    assert p["per_trade"] == 14250  # 15,000 x 3 x 95% (5% margin kept free) / 3
    a, b, c = p["orders"]
    assert a["qty"] == 28 and a["stop_price"] == 515.0 and a["max_loss_rs"] == 420
    assert b["qty"] == 0 and "skip" in b
    assert c["qty"] == 7 and p["exposure"] == 28 * 500 + 7 * 2000
    assert p["exposure"] <= 15000 * 3 * 0.95


def test_untradable_stocks_blocked():
    assert intraday_block("SPICEJET")
    assert intraday_block("ABC", 12.0)
    assert intraday_block("RELIANCE", 1300.0) is None


def test_jev_mode_defaults_to_tested_mode(monkeypatch):
    monkeypatch.delenv("JEV_MODE", raising=False)
    assert jev._mode(None) == rules.config().get("jev_mode")
    monkeypatch.setenv("JEV_MODE", "filter")
    assert jev._mode(None) == "filter"


def test_monte_carlo_display_odds_are_calibrated():
    import numpy as np
    from app.signals import montecarlo
    rng = np.random.default_rng(1)
    px = 100 * np.exp(np.cumsum(rng.normal(0, 0.015, 400)))
    res = montecarlo.evaluate(px, None, 1, 4000, seed=3)
    plan = res["plan"]
    # a 2.5-sigma intraday stop is touched ~2% of days, not the ~10% of the old 1-sigma internal plan
    assert 0.005 < plan["p_stop"] < 0.05
    assert plan["stop_pct"] >= 2.5 * res["daily_vol_pct"] - 0.01
    assert -0.3 < plan["expectancy_pct"] < 0  # no signal: expectancy is roughly minus the costs
    # bullish odds are pulled toward what actually happened; bearish odds were already right
    assert montecarlo.calibrated_p_up(0.56, 1) < 0.50
    assert abs(montecarlo.calibrated_p_up(0.43, 1) - 0.43) < 0.01
    assert montecarlo.calibrated_p_up(0.56, 5) == 0.56
    wide = montecarlo.evaluate(px, None, 5, 4000, seed=3)["range_pct"]
    assert wide["p95"] - wide["p5"] > 0


def test_today_decision_follows_the_clock():
    from datetime import datetime, timezone, timedelta
    from app.signals import playbook
    ist = timezone(timedelta(hours=5, minutes=30))
    orders = [{"ticker": "SBIN", "qty": 7}, {"ticker": "X", "qty": 0, "skip": True}]
    pb = {"context": {"nifty_prev_close": 26000.0}, "capital_plan": {"orders": orders}, "all_calls": [],
          "session": "Mon 14 Dec"}
    st = {"state": "final", "orders": orders, "locked_at": "08:45"}

    def at(h, m, day=11, ctx=None):
        return playbook.today_decision({**pb, "context": ctx or pb["context"]}, st, datetime(2026, 12, day, h, m, tzinfo=ist))

    assert at(8, 50)["state"] == "trade" and at(8, 50)["count"] == 1
    assert at(8, 50)["skip_if_nifty_above"] == 26078.0
    assert at(9, 10)["state"] == "trade"
    assert at(9, 20)["state"] == "late_ok"
    assert at(9, 40)["state"] == "late_small"
    assert at(11, 0)["state"] == "too_late"
    assert at(16, 0)["state"] == "closed" and at(10, 0, day=12)["state"] == "closed"
    gapped = at(9, 20, ctx={"nifty_prev_close": 26000.0, "nifty_gap": 0.006})
    assert gapped["state"] == "no_trade" and "+0.60%" in gapped["detail"]
    none = playbook.today_decision(
        {**pb, "capital_plan": {"orders": []}, "all_calls": [
            {"horizon_days": 1, "action": "SELL", "blocked_by": ["India VIX in its top third (x)"]}]},
        {"state": "final", "orders": []}, datetime(2026, 12, 11, 8, 50, tzinfo=ist))
    assert none["state"] == "no_trade" and none["detail"].startswith("India VIX")


def test_pool_repick_reproduces_the_walk_forward():
    """The live monthly re-pick is the walk-forward process: same picks, same out-of-sample record."""
    from app.signals import pool
    days = pool.seed()["days"]
    assert len(days) > 200
    dec = pool.pick(days, "2026-12")
    assert dec["rule"] == {"min_net": 0.3, "k": 99, "vix": 0.66, "ngap": 0.003, "trend": None}
    assert pool.as_rule(dec)["top"] == 5  # the account trades at most 5
    oos = []
    for m in sorted({d[:7] for d in days if d[:7] >= "2026-03"}):
        r = pool.pick(days, m)["rule"]
        oos += [pool.day_return(days[d], r) for d in sorted(days) if d[:7] == m]
    assert abs(sum(oos) / len(oos) * 100 - 0.076) < 0.001 and round(pool.tstat(oos), 2) == 2.01


def test_learned_rule_overlays_the_shipped_rule():
    from app.signals import rules
    try:
        rules.set_learned({"min_net": 0.5, "vix": 0.5, "ngap": 0.0, "tr5_max": 0.01, "top": 3})
        c = rules.config()["calls"]["SELL 1D"]
        assert c["rule"]["min_net"] == 0.5 and c["rank"]["top"] == 3
        chk = rules.check("SELL", 1, {"net": -0.6, "vix_pct": 0.4, "nifty_tr5": 0.02})
        assert not chk["tradable"] and any("5 days" in b for b in chk["blocked_by"])
        assert rules.check("SELL", 1, {"net": -0.4, "vix_pct": 0.4})["blocked_by"][0].startswith("signal 0.40")
    finally:
        rules.set_learned(None)
    assert rules.config()["calls"]["SELL 1D"]["rule"]["min_net"] == 0.3


async def test_pool_records_settles_and_learns(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.signals import ledger, market, pool
    monkeypatch.setattr(ledger, "LOCAL_DIR", tmp_path)
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    pool._mem.clear(); pool._rule.clear(); pool._rule_miss.clear(); pool._last_post.clear()
    ledger._bundles.clear(); ledger._bundle_new.clear()
    ist = timezone(timedelta(hours=5, minutes=30))

    def call(t, net, vel, price, tradable=True, why=None):
        return {"ticker": t, "horizon_days": 1, "action": "SELL", "signal": {"net": net}, "price": price,
                "features": {"velocity": vel}, "tradable": tradable, "blocked_by": [why] if why else []}
    pb = {"context": {"vix_pct": 0.4, "nifty_tr5": 0.0}, "market": {"open": False},
          "all_calls": [call("SBIN", -0.5, 9, 1000), call("TCS", -0.4, 3, 3000, False, "ranked #6 by news velocity")]}
    await pool.observe(pb, now=datetime(2026, 12, 14, 8, 50, tzinfo=ist))
    later = {**pb, "market": {"open": True}, "all_calls": pb["all_calls"] + [call("ITC", -0.6, 5, 400)]}
    await pool.observe(later, now=datetime(2026, 12, 14, 11, 0, tzinfo=ist))
    rec = pool._mem["2026-12-14"]
    assert [c["t"] for c in rec["cands"]] == ["SBIN", "TCS"] and rec["post"][0]["t"] == "ITC"

    async def ohlc(sym, rng="3mo"):
        if sym == "^NSEI":
            return {"2026-12-11": [1, 1, 1, 100.0], "2026-12-14": [100.2, 1, 1, 100.0], "2026-12-15": [1, 1, 1, 1]}
        px = {"SBIN.NS": [1000, 0, 0, 990], "TCS.NS": [3000, 0, 0, 3030], "ITC.NS": [404, 0, 0, 398]}[sym]
        return {"2026-12-14": px}
    monkeypatch.setattr(market, "daily_ohlc", ohlc)
    assert await pool.settle(datetime(2026, 12, 15, 8, 0, tzinfo=ist)) == 1
    rec = pool._mem["2026-12-14"]
    assert rec["ngap"] == 0.002 and rec["cands"][0]["r_oc"] == -0.01 and rec["post"][0]["r_rc"] == -0.005
    s = await pool.summary()
    assert s["live_days"] == 1 and s["groups"]["traded"]["n"] == 1 and "post-lock news" in s["groups"]
    assert s["groups"]["blocked: outside the top 5 by news velocity"]["n"] == 1
    lt = {c["t"]: c for c in s["latest"]["cands"]}
    assert s["latest"]["date"] == "2026-12-14" and lt["TCS"]["why"].startswith("ranked #6") and lt["TCS"]["pct"] < 0
    assert s["latest"]["post"][0]["t"] == "ITC"
    lr = await pool.learned(datetime(2027, 1, 4, 8, 0, tzinfo=ist))
    assert lr["live_days"] == 1 and lr["rule"]["min_net"] in (0.3, 0.5)
    assert "guard" in lr and lr["guard"]["learner_on"] in (True, False)
    assert s["background"] and "log" in s["background"] and s["background"]["memory"]


def test_background_learning_reproduces_the_simulation():
    """pool.replay + pool.guard on the backtest year give scripts/sim_learning.py's result (no stops):
    frozen +0.088%/day, learner alone +0.113%, learner with the monthly guard +0.104%."""
    from app.signals import pool
    days = pool.seed()["days"]
    months = sorted({d[:7] for d in days if d[:7] >= pool.EVAL_START})
    rbm = {m: pool.pick(days, m)["rule"] for m in months}
    ev = {d for d in days if d[:7] >= pool.EVAL_START}
    r = pool.replay(days, rbm, ev)
    system = []
    for m in months:
        on = pool.guard(days, m, rbm)["learner_on"]
        system += [r[d][1] if on else r[d][0] for d in sorted(x for x in ev if x[:7] == m)]
    avg = lambda xs: round(sum(xs) / len(xs) * 100, 3)  # noqa: E731
    assert avg([r[d][0] for d in sorted(ev)]) == 0.088
    assert avg([r[d][1] for d in sorted(ev)]) == 0.113
    assert avg(system) == 0.104


def test_learner_only_reorders_never_adds_or_removes(monkeypatch):
    monkeypatch.setattr(playbook.rules, "config", lambda: {"calls": {"SELL 1D": {"rank": {"by": "velocity", "top": 2}},
                                                                      "BUY 1D": {"rank": {"by": "velocity", "top": 1}}}})

    def rows():
        r = [{"action": "SELL", "horizon_days": 1, "tradable": True, "blocked_by": [], "edge_sigma": -0.3,
              "features": {"velocity": v}, "ticker": t} for t, v in (("A", 0.5), ("B", 0.9), ("C", 0.55))]
        r.append({"action": "SELL", "horizon_days": 1, "tradable": False, "blocked_by": ["VIX"], "edge_sigma": -0.3,
                  "features": {"velocity": 2.0}, "ticker": "X"})  # filtered out: must stay out
        r += [{"action": "BUY", "horizon_days": 1, "tradable": True, "blocked_by": [], "edge_sigma": 0.3,
               "features": {"velocity": v}, "ticker": t} for t, v in (("P", 0.2), ("Q", 0.8))]
        return r
    plain, learned = rows(), rows()
    playbook._apply_rank(plain)
    playbook._apply_rank(learned, lambda t: {"A": 1.0, "C": -1.0, "X": 1.0, "P": 1.0}.get(t, 0.0))
    pick = lambda rs, side: {r["ticker"] for r in rs if r["tradable"] and r["action"] == side}  # noqa: E731
    assert pick(plain, "SELL") == {"B", "C"} and pick(learned, "SELL") == {"A", "B"}   # A boosted past C
    assert pick(plain, "BUY") == pick(learned, "BUY") == {"Q"}                          # BUY untouched
    assert not next(r for r in learned if r["ticker"] == "X")["tradable"]                # filters untouched
    assert len(pick(learned, "SELL")) == 2 and "sector track record" in next(r for r in learned if r["ticker"] == "C")["blocked_by"][-1]


async def test_learner_switches_off_when_far_behind(tmp_path, monkeypatch):
    """The catastrophe switch: learner on by the monthly guard, but 2.5% behind the frozen copy this month."""
    from app.signals import ledger, pool
    monkeypatch.setattr(ledger, "LOCAL_DIR", tmp_path)
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    pool._mem.clear(); pool._rule.clear(); pool._rule_miss.clear(); pool._state.clear()
    ledger._bundles.clear(); ledger._bundle_new.clear()
    rule = {"min_net": 0.3, "k": 5, "vix": None, "ngap": None, "trend": None}
    pool._rule["2027-02"] = {"rule": rule, "guard": {"learner_on": True, "days": 60, "learner_pct": 3.0, "frozen_pct": 1.0, "why": "x"}}
    monkeypatch.setattr(pool, "seed", lambda: {"days": {}})
    # A (Financials) has the higher velocity; the memory learns that a whole sector wins as shorts, so the
    # learner prefers it; then this month that preference loses badly against the frozen pick.
    hist = {f"2027-01-{i:02d}": {"cands": [{"t": "HDFCBANK", "net": -0.6, "vel": 0.2, "r_oc": -0.02},
                                            {"t": "TCS", "net": -0.6, "vel": 0.9, "r_oc": 0.0}], "vix_pct": 0.3, "ngap": 0.0}
            for i in range(4, 30)}
    feb = {f"2027-02-{i:02d}": {"cands": [{"t": "HDFCBANK", "net": -0.6, "vel": 0.5, "r_oc": 0.01},
                                           {"t": "TCS", "net": -0.6, "vel": 0.6, "r_oc": -0.01}], "vix_pct": 0.3, "ngap": 0.0}
           for i in range(1, 4)}

    async def live():
        return {**hist, **feb}
    monkeypatch.setattr(pool, "live_days", live)
    monkeypatch.setattr(pool, "K_CAP", 1)
    monkeypatch.setattr(pool, "LEARNER_ENABLED", True)
    s = await pool.learning_state(datetime(2027, 2, 5, 8, 0, tzinfo=IST))
    assert s["guard"]["learner_on"] and s["killed"] and not s["learner_on"] and s["month_gap_pct"] < -2.5
    assert "switched off" in s["log"]


def test_charges_match_nse_rates_and_flag_flat_brokerage(monkeypatch):
    """0.03%-capped intraday brokerage: ~0.106% a round trip, inside the backtest's 0.136%. A flat Rs 20
    per order broker costs ~0.6% on FIOS's trade size and wipes out the edge: the plan must say so."""
    monkeypatch.delenv("FIOS_BROKERAGE_PCT", raising=False)
    monkeypatch.delenv("FIOS_BROKERAGE_CAP", raising=False)
    assert abs(playbook.charges(8364) / 8364 * 100 - 0.106) < 0.002
    five = [{"ticker": f"S{i}", "action": "SELL", "horizon_days": 1, "price": 1000.0, "plan": {"stop_pct": 3.0}}
            for i in range(5)]  # a normal day: five shorts of about Rs 8,500
    plan = playbook.capital_plan([dict(t) for t in five], 15000)
    assert plan["charges_pct"] < playbook.COST_BUDGET_PCT and plan["cost_check"] is None
    assert plan["orders"][0]["charges_rs"] > 0
    monkeypatch.setenv("FIOS_BROKERAGE_PCT", "100")  # flat Rs 20 per order
    plan = playbook.capital_plan([dict(t) for t in five], 15000)
    assert plan["charges_pct"] > 0.4 and "0.03% capped" in plan["cost_check"]


# ── high-VIX days: idle-money tip and the fear-day paper basket ──

def _fear_rows():
    def row(t, act, h, vel, sat=0.0):
        return {"ticker": t, "name": t, "action": act, "horizon_days": h, "price": 100.0, "drivers": ["d"],
                "signal": {"net": 0.5, "satellite_share": sat}, "features": {"velocity": vel}}
    return [row("A", "BUY", 5, 0.2), row("B", "STRONG BUY", 5, 0.9), row("C", "SELL", 5, 0.95), row("D", "BUY", 1, 0.99),
            row("E", "BUY", 5, 0.5, sat=0.9), row("F", "BUY", 5, None), row("G", "BUY", 5, 0.3), row("H", "BUY", 5, 0.4),
            row("I", "BUY", 5, 0.1)]


def test_fear_paper_picks_top5_buy5d_by_velocity_only_when_vix_high():
    from app.signals import playbook
    lim = playbook.fear_vix_limit()
    hi = playbook.fear_paper(_fear_rows(), {"vix_pct": lim + 0.1}, True)
    assert hi["active"] and [p["ticker"] for p in hi["picks"]] == ["B", "H", "G", "A", "I"]  # no SELL, 1D, satellite
    assert playbook.fear_paper(_fear_rows(), {"vix_pct": lim - 0.1}, True) == {**hi, "active": False, "picks": [],
                                                                                 "vix_pct": lim - 0.1}
    off = playbook.fear_paper(_fear_rows(), {"vix_pct": lim + 0.1}, False)
    assert off["active"] and off["picks"] == [] and "Jev" in off["why_none"]


def test_idle_tip_only_on_vix_blocked_days():
    from datetime import datetime, timezone
    from app.signals import playbook
    lim = playbook.fear_vix_limit()
    now = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)
    pb = {"jev": {"ok": True}, "all_calls": [], "capital_plan": {"orders": []}, "context": {"vix_pct": lim + 0.1},
          "fear_paper": {"picks": [{"ticker": "B"}]}}
    d = playbook.today_decision(pb, {}, now)
    assert "LIQUIDBEES" in d["idle_tip"] and "Paper test running" in d["idle_tip"] and "orders" not in d["idle_tip"][:60]
    assert "idle_tip" not in playbook.today_decision({**pb, "context": {"vix_pct": lim - 0.1}}, {}, now)


def test_delivery_charges_match_backtest_schedule():
    from app.signals import playbook
    c = playbook.delivery_charges(3000)
    assert 18 < c < 26  # STT 0.2% (6) + DP 15.93 + brokerage 1.8 + stamp/fees
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from bt_fear_regime import charges as bt_charges
    assert abs(c - bt_charges(3000, etf=False)) < 0.01  # same schedule the backtest was scored with


def test_fear_basket_scored_after_five_sessions_with_delivery_charges():
    from app.signals import ledger, playbook
    sessions = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]
    bars = {"A": {d: [100, 101, 99, 100] for d in sessions}, "B": {d: [50, 51, 49, 50] for d in sessions}}
    bars["A"]["2026-12-07"] = [100, 111, 100, 110]   # 5th session close: +10%
    bars["A"]["2026-12-08"] = [110, 130, 110, 130]   # after the exit: ignored
    rec = {"date": "2026-12-01", "fear_buys": [{"ticker": "A"}, {"ticker": "B"}]}
    b = ledger.score_basket(rec, bars, sessions)
    cost = playbook.delivery_charges(7500) / 7500
    assert b["status"] == "closed" and b["exit_day"] == "2026-12-07"
    assert abs(b["net_pct"] - 100 * ((0.10 - cost) + (0 - cost)) / 2) < 0.01
    open_b = ledger.score_basket({**rec, "date": "2026-12-04"}, bars, sessions)
    assert open_b["status"] == "open" and open_b.get("exit_day") is None
    assert ledger.score_basket({"date": "2026-12-01", "fear_buys": []}, bars, sessions)["status"] == "none"


async def test_sector_learner_is_switched_off(tmp_path, monkeypatch):
    """Turned off after the 2022-25 test: even when the monthly guard says on, the plain ranking trades."""
    from app.signals import ledger, pool
    assert pool.LEARNER_ENABLED is False
    monkeypatch.setattr(ledger, "LOCAL_DIR", tmp_path)
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    pool._mem.clear(); pool._rule.clear(); pool._rule_miss.clear(); pool._state.clear()
    rule = {"min_net": 0.3, "k": 5, "vix": None, "ngap": None, "trend": None}
    pool._rule["2027-02"] = {"rule": rule, "guard": {"learner_on": True, "days": 60, "learner_pct": 3.0, "frozen_pct": 1.0, "why": "x"}}
    monkeypatch.setattr(pool, "seed", lambda: {"days": {}})
    days = {f"2027-01-{i:02d}": {"cands": [{"t": "TCS", "net": -0.6, "vel": 0.9, "r_oc": 0.0}], "vix_pct": 0.3, "ngap": 0.0}
            for i in range(4, 30)}

    async def live():
        return days
    monkeypatch.setattr(pool, "live_days", live)
    s = await pool.learning_state(datetime(2027, 2, 5, 8, 0, tzinfo=IST))
    assert s["learner_on"] is False and "switched off" in s["log"]


def test_close_before_uses_the_last_session_not_the_one_before_it():
    # Sat 12 Dec evening, planning Mon 14 Dec: Yahoo's 1-day chart is Fri 11 Dec (bars), whose
    # chartPreviousClose is Thu's close. The close before Monday's session is Friday's.
    fri_1525 = int(datetime(2026, 12, 11, 15, 25, tzinfo=IST).timestamp())
    res = {"meta": {"regularMarketPrice": 300.75, "chartPreviousClose": 294.8},
           "timestamp": [fri_1525], "indicators": {"quote": [{"close": [300.75], "open": [299.0]}]}}
    q = market._quote_from(res)
    assert q["bar_day"] == "2026-12-11"
    assert market.close_before(q, "2026-12-14") == 300.75      # after the close / pre-open Monday
    assert market.close_before(q, "2026-12-11") == 294.8       # during Friday's own session
    assert market.close_before({"price": 10.0, "prev_close": 9.0}, "2026-12-14") == 9.0  # no bars: Yahoo's own


def test_plan_snapshot_prices_are_the_close_before_the_session(monkeypatch):
    # the 08:45 rebuild prices the board at the close before that session, not two sessions back
    sq = {"price": 300.75, "prev_close": 294.8, "bar_day": "2026-12-11"}
    pre_open_mon = datetime(2026, 12, 14, 8, 45, tzinfo=IST)
    assert market.close_before(sq, market.session_cutoff(pre_open_mon)) == 300.75


async def test_missing_nifty_bar_does_not_turn_a_trading_day_into_a_holiday(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app.signals import ledger, market, pool
    monkeypatch.setattr(ledger, "LOCAL_DIR", tmp_path)
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    pool._mem.clear(); pool._rule.clear(); pool._rule_miss.clear(); pool._last_post.clear()  # noqa: E702
    ledger._bundles.clear(); ledger._bundle_new.clear()  # noqa: E702
    ist = timezone(timedelta(hours=5, minutes=30))
    call = {"ticker": "SBIN", "horizon_days": 1, "action": "SELL", "signal": {"net": -0.5}, "price": 1000,
            "features": {"velocity": 9}, "tradable": True, "blocked_by": []}
    pb = {"context": {"vix_pct": 0.4, "nifty_tr5": 0.0}, "market": {"open": False}, "all_calls": [call]}
    await pool.observe(pb, now=datetime(2026, 12, 15, 8, 50, tzinfo=ist))

    async def ohlc(sym, rng="3mo"):  # Yahoo lost the Nifty's 15 Dec bar (it happened)
        if sym == "^NSEI":
            return {"2026-12-14": [1, 1, 1, 100.0], "2026-12-16": [100.2, 1, 1, 100.0]}
        return {"2026-12-15": [1000, 0, 0, 990]}
    monkeypatch.setattr(market, "daily_ohlc", ohlc)
    assert await pool.settle(datetime(2026, 12, 16, 17, 0, tzinfo=ist)) == 1
    rec = pool._mem["2026-12-15"]
    assert not rec.get("holiday") and rec["ngap"] is None and rec["cands"][0]["r_oc"] == -0.01
