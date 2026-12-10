import numpy as np
import pytest

from app.signals import montecarlo as mc


def _px(n=400, vol=0.015, seed=1):
    r = np.random.default_rng(seed).normal(0, vol, n)
    return 100 * np.exp(np.cumsum(r))


def test_zero_drift_is_coin_flip():
    sim = mc.simulate_paths(_px(), 5, 8000, 0.0, seed=7)
    p_up = (sim["logp"][:, -1] > 0).mean()
    assert 0.44 < p_up < 0.56


def test_event_drift_shifts_odds_and_is_deterministic():
    up = mc.simulate_paths(_px(), 5, 8000, 0.02, seed=7)["logp"][:, -1]
    dn = mc.simulate_paths(_px(), 5, 8000, -0.02, seed=7)["logp"][:, -1]
    assert (up > 0).mean() > 0.6 > 0.4 > (dn > 0).mean()
    again = mc.simulate_paths(_px(), 5, 8000, 0.02, seed=7)["logp"][:, -1]
    assert np.allclose(up, again)


def test_event_drift_saturates_and_respects_priced_in():
    big, _ = mc._event_drift({"net": 9.0, "confidence": 1.0}, 0.02)
    assert 0 < big <= mc.TILT_SIGMAS * 0.02 + 1e-9
    fresh, _ = mc._event_drift({"net": 1.0, "confidence": 1.0}, 0.02)
    priced, why = mc._event_drift({"net": 1.0, "confidence": 1.0, "reaction_pct": 5.0}, 0.02)
    assert priced == 0 and fresh > 0 and any("already moved" in w for w in why)
    half, _ = mc._event_drift({"net": 1.0, "confidence": 1.0, "conflicted": True}, 0.02)
    assert half == pytest.approx(fresh / 2)
    none, _ = mc._event_drift(None, 0.02)
    assert none == 0


def test_trade_first_touch():
    logp = np.log(np.array([[1.0, 1.03, 0.95], [1.0, 0.98, 1.05], [1.0, 1.001, 1.002]]))
    t = mc._trade(logp, 1, tgt=0.02, stp=0.015)
    assert t["p_target"] == pytest.approx(1 / 3) and t["p_stop"] == pytest.approx(1 / 3)


def test_decide_rules():
    good = {"expectancy_pct": 0.5}
    bad = {"expectancy_pct": -0.5}
    assert mc.decide(0.63, 0.01, {"bias": "bullish"}, good, bad)[0] == "STRONG BUY"
    assert mc.decide(0.63, 0.01, {"bias": "bullish", "conflicted": True}, good, bad)[0] == "BUY"
    assert mc.decide(0.37, -0.01, {"bias": "bearish"}, bad, good)[0] == "STRONG SELL"
    assert mc.decide(0.44, -0.01, None, bad, good)[0] == "SELL"
    assert mc.decide(0.51, 0.001, None, good, bad)[0] == "HOLD"


@pytest.mark.asyncio
async def test_run_with_mocked_history(monkeypatch):
    async def fake_closes(sym):
        return _px()
    monkeypatch.setattr(mc, "closes", fake_closes)
    sig = {"net": 1.2, "bias": "bullish", "confidence": 0.9, "events": [{"label": "Defence orders: more"}]}
    r = await mc.run("HAL", sig, horizon=5, paths=3000, detail=True)
    assert r["action"] in {"BUY", "STRONG BUY"} and r["p_up"] > 0.54
    assert len(r["fan"]) == 5 and r["fan"][-1]["p5"] < r["fan"][-1]["p50"] < r["fan"][-1]["p95"]
    assert r["plan"]["target"] > r["price"] > r["plan"]["stop"]
    assert await mc.run("NOTATICKER", None) is None


def test_weak_signal_gate():
    good = {"expectancy_pct": 0.5}
    assert mc.decide(0.7, 0.02, {"net": 0.1, "bias": "bullish"}, good, good)[0] == "HOLD"
    assert mc.decide(0.7, 0.02, {"net": 0.5, "bias": "bullish"}, good, good)[0] == "STRONG BUY"
