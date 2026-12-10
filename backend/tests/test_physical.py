"""Satellite / physical layer: anomaly detection, explicit hits through the engine, velocity,
and the playbook's top-k ranking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.signals import physical, playbook
from app.signals.engine import build_events, detect

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def _series(normal: int, last7: int, n: int = 400):
    d0 = datetime(2025, 11, 1)
    return [((d0 + timedelta(days=i)).strftime("%Y-%m-%d"), last7 if i >= n - 7 else normal, 0) for i in range(n)]


def test_chokepoint_fresh_drop_detected():
    a = physical.chokepoint_anomaly(_series(40, 20))
    assert a["change"] == -0.5
    assert a["yoy"] == -0.5


def test_chokepoint_tiny_base_is_not_an_alert():
    # a strait that is already closed (Hormuz-like ~1 tanker/day) must not raise a fresh alert
    a = physical.chokepoint_anomaly(_series(1, 0))
    assert a["change"] is None


def test_chokepoint_short_history_ignored():
    assert physical.chokepoint_anomaly(_series(40, 20, n=30)) is None


def _pts(lat, lng, when, n, frp=30.0):
    return [{"lat": lat, "lng": lng, "date": when.strftime("%Y-%m-%d"), "time": when.strftime("%H%M"), "frp": frp}
            for _ in range(n)]


def test_thermal_spike_vs_site_baseline():
    lat, lng = 22.35, 69.85  # Jamnagar
    pts = []
    for d in range(2, 8):
        pts += _pts(lat, lng, NOW - timedelta(days=d), 1, frp=5)
    pts += _pts(lat, lng, NOW - timedelta(hours=3), 8, frp=40)
    rows = {r["site"]: r for r in physical.thermal_anomalies(pts, now=NOW)}
    j = rows["Jamnagar refinery (Reliance)"]
    assert j["spike"] and j["last24h"] == 8


def test_thermal_routine_flaring_is_not_a_spike():
    lat, lng = 22.35, 69.85
    pts = []
    for d in range(1, 8):
        pts += _pts(lat, lng, NOW - timedelta(days=d, hours=-1), 5, frp=8)
    rows = {r["site"]: r for r in physical.thermal_anomalies(pts, now=NOW)}
    assert not rows["Jamnagar refinery (Reliance)"]["spike"]


def test_explicit_hits_bypass_keyword_detection():
    it = physical._item("Satellite heat spike at Jamnagar", [("company:RELIANCE", -1)], published=NOW)
    hits = detect(it)
    assert [(h.driver, h.direction) for h in hits] == [("company:RELIANCE", -1)]
    # unknown drivers are dropped rather than crashing the engine
    bad = physical._item("x", [("no_such_driver", 1)], published=NOW)
    assert detect(bad) == []


def test_satellite_items_become_events_with_velocity():
    items = [physical._item(f"Hormuz tanker transits down {i}", [("crude_oil", 1)], published=NOW - timedelta(hours=h))
             for i, h in enumerate((1, 2, 10, 20))]
    evs = build_events(items, now=NOW)
    ev = next(e for e in evs if e.driver == "crude_oil")
    assert ev.velocity == 0.5
    assert ev.to_dict()["velocity"] == 0.5


def test_playbook_rank_keeps_top_k(monkeypatch):
    monkeypatch.setattr(playbook.rules, "config", lambda: {"calls": {"SELL 1D": {"rank": {"by": "velocity", "top": 2}}}})
    rows = [{"action": "SELL", "horizon_days": 1, "tradable": True, "blocked_by": [], "edge_sigma": -0.3,
             "features": {"velocity": v}, "ticker": t} for t, v in (("A", 0.1), ("B", 0.9), ("C", 0.5))]
    playbook._apply_rank(rows)
    keep = {r["ticker"] for r in rows if r["tradable"]}
    assert keep == {"B", "C"}
    a = next(r for r in rows if r["ticker"] == "A")
    assert a["rank"]["position"] == 3 and "ranked #3" in a["blocked_by"][0]
