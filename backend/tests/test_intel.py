"""Intel feeds: prediction-market classification and moves, quakes, military surges, CFTC."""

from __future__ import annotations

import json

from app.signals import intel
from app.signals.engine import detect


def _m(q, p, chg, vol=100000):
    return {"question": q, "outcomePrices": json.dumps([str(p), str(1 - p)]), "oneDayPriceChange": chg,
            "volume24hr": vol, "slug": "x"}


def test_classify():
    assert intel.classify_market("Will the Fed cut rates in March?") == ("us_rates", -1)
    assert intel.classify_market("Will Iran close the Strait of Hormuz by June?") == ("middle_east", 1)
    assert intel.classify_market("Russia x Ukraine ceasefire in 2026?") == ("russia_ukraine", -1)
    assert intel.classify_market("Who will win the Super Bowl?") is None


def test_prediction_move_becomes_signal():
    items, rows = intel.prediction_signals([_m("Will the Fed cut rates in March?", 0.62, 0.12),
                                            _m("Will the Fed hike rates in 2026?", 0.10, 0.01),
                                            _m("Will Iran close the Strait of Hormuz?", 0.30, 0.08, vol=1000)])
    assert len(rows) == 3 and len(items) == 1          # small move and thin market are not signals
    hit = detect(items[0])[0]
    assert (hit.driver, hit.direction) == ("us_rates", -1)  # cut more likely -> rates down


def test_quake_regions():
    geo = {"features": [
        {"properties": {"mag": 6.4, "place": "Nepal", "time": 1796900000000, "url": "u"}, "geometry": {"coordinates": [84.0, 28.0, 10]}},
        {"properties": {"mag": 6.9, "place": "Chile", "time": 1796900000000}, "geometry": {"coordinates": [-71.0, -30.0, 10]}},
        {"properties": {"mag": 5.0, "place": "Iran", "time": 1796900000000}, "geometry": {"coordinates": [55.0, 30.0, 10]}}]}
    items, rows = intel.quake_signals(geo)
    assert [r["region"] for r in rows] == ["India / Himalaya"]
    assert detect(items[0])[0].driver == "india_disaster"


def test_military_surge_needs_baseline():
    ac = [{"lat": 27.0, "lon": 52.0}] * 14 + [{"lat": 48.0, "lon": 35.0}] * 3
    counts = intel.count_hotspots(ac)
    assert counts["Persian Gulf / Iran"] == 14 and counts["Black Sea / Ukraine"] == 3
    items, _ = intel.surge_signals(counts, {})
    assert items == []  # no history yet: no surge claims
    items, rows = intel.surge_signals(counts, {"Persian Gulf / Iran": [4] * 20, "Black Sea / Ukraine": [3] * 20})
    assert len(items) == 1 and detect(items[0])[0].driver == "middle_east"


def test_positioning():
    rs = [{"report_date_as_yyyy_mm_dd": f"2026-11-{d:02d}T00:00:00", "m_money_positions_long_all": str(100 + d),
           "m_money_positions_short_all": "50", "open_interest_all": "1000"} for d in (3, 10, 17, 24)]
    out = intel.positioning_rows({"GOLD": rs})
    assert out[0]["managed_money_net"] == 74 and out[0]["change_1w"] == 7
