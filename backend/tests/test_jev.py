import pytest

from app.signals import jev


def test_disabled_without_key(monkeypatch):
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    assert not jev.enabled()


def test_parse_shapes():
    resp = {"answers": {"moves_india": {"noul": 0.82}, "already_moved": {"probability": 0.1},
                        "driver": {"choice": "crude_oil", "confidence": 0.9, "probabilities": {"crude_oil": 0.9}}}}
    a = jev.parse(resp)
    assert a["moves_india"] == 0.82 and a["already_moved"] == 0.1
    assert a["driver"] == "crude_oil" and a["driver_confidence"] == 0.9


def test_questions_include_direction_for_driver():
    q = jev.questions("crude_oil")
    assert q["direction"]["criteria"]["up"] == "crude up"
    assert q["on_topic"]["type"] == "noul" and "driver" not in q  # no long driver list: keeps tokens low


def test_off_topic_is_downweighted():
    m, notes = jev.verdict({"moves_india": 0.8, "on_topic": 0.1}, "crude_oil", 1)
    assert m < 1 and any("not really about" in n for n in notes)


@pytest.mark.parametrize("ans,expect_lt1", [
    ({"moves_india": 0.1}, True),
    ({"moves_india": 0.9, "already_moved": 0.9}, True),
    ({"moves_india": 0.9, "driver": "gold", "driver_confidence": 0.8}, True),
    ({"moves_india": 0.9, "direction": "down", "direction_confidence": 0.9}, True),
    ({"moves_india": 0.9, "driver": "crude_oil", "driver_confidence": 0.9, "direction": "up"}, False),
])
def test_verdict(ans, expect_lt1):
    m, notes = jev.verdict(ans, "crude_oil", +1)
    assert (m < 1) == expect_lt1 and (notes or not expect_lt1)
    assert jev.verdict(None, "crude_oil", 1) == (1.0, [])
