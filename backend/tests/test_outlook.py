"""Commodity outlook: news pressure through linked drivers, features, combining with Jev."""

from __future__ import annotations

import numpy as np

from app.signals import outlook, physical


def _ev(driver, direction, intensity=1.0, confidence=1.0):
    return {"driver": driver, "direction": direction, "intensity": intensity, "confidence": confidence,
            "label": driver, "items": [{"title": f"{driver} headline"}]}


def test_news_pressure_uses_links_and_signs():
    links = outlook.COMMODITIES["GOLD"]["links"]
    p, why = outlook.news_pressure([_ev("middle_east", +1), _ev("us_rates", +1), _ev("monsoon", +1)], links)
    assert abs(p - (0.5 - 0.6)) < 1e-9          # escalation pushes gold up, higher US rates push it down
    assert [w["label"] for w in why] == ["us_rates", "middle_east"]


def test_features_and_score():
    px = list(np.linspace(100, 120, 120))       # steady uptrend
    macro = {"DXY": list(np.linspace(100, 98, 120)), "US10Y": list(np.linspace(4.5, 4.4, 120))}
    f = outlook.features("GOLD", [_ev("gold", +1)], px, macro, None)
    assert f["momentum"] > 0.9 and f["news"] > 0.7
    assert f["macro"] > 0                        # weaker dollar and lower yields are good for gold
    assert f["score"] > 0.5 and f["physical"] == 0.0


def test_physical_supply_drop_pushes_crude_up():
    px = [80.0] * 120
    flows = {"world_supply": {"change": -0.3}}
    f = outlook.features("BRENT", [], px, {}, flows)
    assert f["physical"] > 0.6 and f["physical_change"] == -0.3


def test_combine_respects_calibration():
    f = {"score": 0.5}
    weak = outlook.combine(f, {"up5": 0.9, "up20": 0.9}, {"5": {"rule_slope": 0.05, "jev_weight": 0.15}})
    strong = outlook.combine(f, {"up5": 0.9, "up20": 0.9}, {"5": {"rule_slope": 0.15, "jev_weight": 0.5}})
    assert strong["5"]["p_reading"] > weak["5"]["p_reading"] > 0.5
    assert strong["5"]["call"] == "NO EDGE" and strong["5"]["p_up"] == 0.5  # untested reading: no call


def test_flow_index_change_and_world_supply():
    days = [f"2026-{m:02d}-{d:02d}" for m in range(1, 7) for d in range(1, 29)]
    s = {d: (50000.0 if i < len(days) - 7 else 25000.0) for i, d in enumerate(days)}
    idx = physical.flow_index({g: s for g in physical.SUPPLY_GROUPS})
    assert idx["gulf_inside"]["change"] == -0.5
    assert idx["world_supply"]["change"] == -0.5


def test_gold_moves_gold_financiers():
    st = {s["ticker"]: s["sign"] for s in outlook.affected_stocks("GOLD")}
    assert st.get("MUTHOOTFIN") == 1 and st.get("TITAN") == -1


def test_calibrated_inputs_and_signal_items():
    f = {"score": -0.9, "news": -0.9, "momentum": 0.8, "macro": -0.5, "physical": 0.0}
    calib = {"20": {"inputs": ["momentum"], "rule_slope": 0.15, "jev_weight": 0.15, "tested": {"rule": True}},
             "5": {"inputs": [], "rule_slope": 0.04, "jev_weight": 0.15, "tested": {"rule": False}}}
    o = outlook.combine(f, {"up5": 0.5, "up20": 0.5}, calib)
    assert o["20"]["call"] == "UP" and o["20"]["proven"]      # only momentum counts for this horizon
    assert o["5"]["call"] == "NO EDGE" and not o["5"]["proven"]
    items = outlook.signal_items({"commodities": [{"id": "GOLD", "name": "Gold", "outlook": o}]})
    assert len(items) == 1 and items[0].extra["hits"][0][:2] == ("gold", 1)
    from app.signals.engine import detect
    assert [(h.driver, h.direction) for h in detect(items[0])] == [("gold", 1)]


def test_outlook_items_do_not_feed_back():
    e = _ev("gold", -1)
    e["items"] = [{"title": "Commodity outlook: Gold likely DOWN", "source": "outlook"}]
    p, why = outlook.news_pressure([e], outlook.COMMODITIES["GOLD"]["links"])
    assert p == 0 and why == []


def test_base_rate_where_it_beat_a_coin_flip_no_edge_elsewhere():
    """2017-2026 (unseen): gold rose in more weeks than it fell; nothing beat a coin flip for natural gas."""
    f = {"score": 0.0, "news": 0.0, "momentum": 0.0, "macro": 0.0, "physical": 0.0}
    calib = {"5": {"inputs": [], "tested": {"rule": False}}, "20": {"inputs": [], "tested": {"rule": False}}}
    gold = outlook.combine(f, None, calib, "GOLD")
    gas = outlook.combine(f, None, calib, "NATGAS")
    assert gold["5"]["edge"] == "base_rate" and gold["5"]["call"] == "UP" and gold["5"]["p_up"] > 0.5
    assert gold["5"]["base"]["base_test"]["z"] >= 1.65
    assert gas["5"]["call"] == gas["20"]["call"] == "NO EDGE" and gas["5"]["p_up"] == 0.5
    # a base-rate call is not a proven news signal: it never feeds the stocks
    assert outlook.signal_items({"commodities": [{"id": "GOLD", "name": "Gold", "outlook": gold}]}) == []
