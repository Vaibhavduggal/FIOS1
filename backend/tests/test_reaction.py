from app.signals import reaction


def q(pc, op, px, day="2026-12-15"):
    return {"prev_close": pc, "day_open": op, "price": px, "day_high": max(op, px), "day_low": min(op, px), "bar_day": day}


def test_reaction_groups_moves_and_marks_gap_fades():
    quotes = {"WELSPUNLIV": q(100, 105, 101), "TRIDENT": q(100, 104, 99), "KPRMILL": q(100, 102, 101),
              "HDFCBANK": q(100, 100.2, 99.5), "INFY": q(100, 99, 98), "BPCL": q(100, 100, 100, day="2026-12-14")}
    board = {"WELSPUNLIV": {"net": 0.6, "events": [{"label": "US tariffs / trade measures on India: trade deal / relief"}]},
             "INFY": {"net": 0.5, "events": [{"label": "x"}]}}
    out = reaction.summarise(quotes, board, "2026-12-15")
    assert out["stocks"] == 5  # BPCL's quote is from an older session
    tex = next(t for t in out["themes"] if t["name"] == "textile export")
    assert tex["gap_pct"] > 3 and tex["faded_pct"] < 0
    fades = {x["ticker"]: x for x in out["gap_fade"]["stocks"]}
    assert set(fades) == {"WELSPUNLIV", "TRIDENT"}  # opened 4%+ up
    # short at 105, now 101: about +3.8% before charges
    assert abs(fades["WELSPUNLIV"]["short_from_open_pct"] - (4 / 105 * 100 - 0.14)) < 0.01
    up = {x["ticker"]: x for x in out["up"]}
    assert up["WELSPUNLIV"]["fios_read"] == "good news" and up["WELSPUNLIV"]["fios_agrees"] is True
    down = {x["ticker"]: x for x in out["down"]}
    assert down["INFY"]["fios_agrees"] is False  # FIOS read good news, the stock fell 2%


def test_reaction_before_the_session():
    out = reaction.summarise({"INFY": q(100, 99, 98, day="2026-12-14")}, {}, "2026-12-15")
    assert out["stocks"] == 0 and "no prices" in out["note"]


def test_panel_fetches_nothing_while_the_list_is_locked(monkeypatch):
    import asyncio
    from datetime import datetime

    from app.signals import reaction
    called = []
    monkeypatch.setattr(reaction, "_build", lambda: called.append(1))
    out = asyncio.run(reaction.view(now=datetime(2026, 12, 16, 8, 50, tzinfo=reaction.IST)))
    assert not called and "paused" in out["note"]
