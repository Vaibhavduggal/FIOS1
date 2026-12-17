"""Forward-test ledger: recording window, locking, scoring like the backtest."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.signals import ledger, minutes, playbook

IST = timezone(timedelta(hours=5, minutes=30))


def _pb(tickers):
    return {"trades": [{"ticker": t, "name": t, "action": "SELL", "horizon_days": 1, "signal": {"net": -0.6},
                        "rank": {"position": i + 1}, "features": {"velocity": 0.3},
                        "plan": {"stop_pct": 2.0, "target_pct": 3.0}, "price": 100.0,
                        "drivers": ["x"], "headlines": ["h"]} for i, t in enumerate(tickers)],
            "watch": [{"ticker": t} for t in tickers]}


@pytest.fixture(autouse=True)
def local_store(tmp_path, monkeypatch):
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    monkeypatch.setattr(ledger, "LOCAL_DIR", tmp_path)
    ledger._mem.clear()
    ledger._last_write.clear()
    ledger._list_cache.clear()
    ledger._status_miss.clear()
    ledger._bundles.clear()
    ledger._bundle_new.clear()


def test_window():
    assert ledger.session_window(datetime(2026, 12, 11, 8, 30, tzinfo=IST)) == "preopen"
    assert ledger.session_window(datetime(2026, 12, 11, 8, 50, tzinfo=IST)) == "final"
    assert ledger.session_window(datetime(2026, 12, 11, 9, 40, tzinfo=IST)) == "late"
    assert ledger.session_window(datetime(2026, 12, 11, 12, 0, tzinfo=IST)) == "late"
    assert ledger.session_window(datetime(2026, 12, 11, 16, 0, tzinfo=IST)) is None
    assert ledger.session_window(datetime(2026, 12, 12, 8, 30, tzinfo=IST)) is None  # Saturday


def test_preopen_updates_then_locks_at_0845():
    run = asyncio.run
    r1 = run(ledger.maybe_record(_pb(["A"]), datetime(2026, 12, 11, 8, 10, tzinfo=IST)))
    r2 = run(ledger.maybe_record(_pb(["A", "B"]), datetime(2026, 12, 11, 8, 30, tzinfo=IST)))
    r3 = run(ledger.maybe_record(_pb(["A", "C"]), datetime(2026, 12, 11, 8, 47, tzinfo=IST)))
    r4 = run(ledger.maybe_record(_pb(["D"]), datetime(2026, 12, 11, 9, 0, tzinfo=IST)))
    assert r1["when"] == "preopen" and not r1["locked"] and [t["ticker"] for t in r2["trades"]] == ["A", "B"]
    assert r3["locked"] and r3["locked_at"] == "08:47" and [t["ticker"] for t in r3["trades"]] == ["A", "C"]
    assert r4 is None  # locked: news after 08:45 never changes the day's list
    ledger._mem.clear()
    saved = run(ledger._get("ledger/2026-12-11.json"))
    assert [t["ticker"] for t in saved["trades"]] == ["A", "C"]


def test_nobody_looked_after_0845_locks_last_preopen_plan():
    run = asyncio.run
    run(ledger.maybe_record(_pb(["A", "B"]), datetime(2026, 12, 11, 8, 30, tzinfo=IST)))
    r = run(ledger.maybe_record(_pb(["C"]), datetime(2026, 12, 11, 9, 30, tzinfo=IST)))
    assert r["locked"] and [t["ticker"] for t in r["trades"]] == ["A", "B"]


def test_lock_respects_another_instance():
    run = asyncio.run
    run(ledger.maybe_record(_pb(["A"]), datetime(2026, 12, 11, 8, 30, tzinfo=IST)))
    stale = dict(ledger._mem["2026-12-11"])
    run(ledger.maybe_record(_pb(["B"]), datetime(2026, 12, 11, 8, 46, tzinfo=IST)))  # instance 1 locks B
    ledger._mem["2026-12-11"] = stale  # instance 2 still holds the unlocked plan in memory
    assert run(ledger.maybe_record(_pb(["C"]), datetime(2026, 12, 11, 8, 50, tzinfo=IST))) is None
    assert [t["ticker"] for t in run(ledger._get("ledger/2026-12-11.json"))["trades"]] == ["B"]


def test_plan_status_provisional_then_final():
    run = asyncio.run
    st = run(ledger.plan_status(datetime(2026, 12, 11, 8, 20, tzinfo=IST)))
    assert st["state"] == "provisional" and st["locks_at"] == "08:45 IST"
    run(ledger.maybe_record(_pb(["A"]), datetime(2026, 12, 11, 8, 46, tzinfo=IST)))
    st = run(ledger.plan_status(datetime(2026, 12, 11, 8, 55, tzinfo=IST)))
    assert st["state"] == "final" and st["locked_at"] == "08:46" and st["trades"][0]["ticker"] == "A"
    # in the evening the next session is being planned: provisional again
    assert run(ledger.plan_status(datetime(2026, 12, 11, 18, 0, tzinfo=IST)))["state"] == "provisional"


def test_late_record_when_no_preopen_then_locked():
    run = asyncio.run
    r = run(ledger.maybe_record(_pb(["A"]), datetime(2026, 12, 14, 9, 40, tzinfo=IST)))
    assert r["when"] == "late" and r["locked"]
    assert run(ledger.maybe_record(_pb(["B"]), datetime(2026, 12, 14, 9, 50, tzinfo=IST))) is None


def _cost(value):
    return playbook.charges(value) / value * 100


def test_score_short_open_to_close():
    t = ledger._entry_from(_pb(["A"]))[0]
    s = ledger.score_trade(t, [100, 101, 96, 97], [20000, 20100, 19900, 20000])
    # no minute bars: bought back at the close plus the backtest's close-to-15:15 drift, NSE charges in rupees
    assert s["exit"] == pytest.approx(97.05, abs=0.01) and s["exit_how"] == "close-est"
    assert s["pnl_pct"] == pytest.approx(3.0 - 0.047 - _cost(100), abs=1e-3)
    assert s["vs_nifty_pct"] == pytest.approx(3.0 - 0.047 - _cost(100), abs=1e-3)
    assert s["win"] and s["target_touched"] and not s["stop_touched"]
    assert ledger.score_trade(t, None, None)["status"] == "pending"


def test_stopped_short_is_scored_at_the_stop_not_the_close():
    t = {**ledger._entry_from(_pb(["A"]))[0], "qty": 10}
    # opened 100, ran to 103 (stop 2% = 102 is hit), closed back at 97: the real trade lost 2%, not won 3%
    s = ledger.score_trade(t, [100, 103, 96, 97], None)
    # the SL-M fills 0.1% beyond the stop, as in the backtest
    assert s["stopped"] and s["exit"] == 102.1 and s["pnl_pct"] == pytest.approx(-2.102 - _cost(1000), abs=1e-3)
    assert not s["win"] and s["pnl_rs"] == pytest.approx(10 * (100 - 102.102) - playbook.charges(1000), abs=0.06)
    assert not ledger.score_trade(t, [100, 101.9, 96, 97], None)["stopped"]


def test_unchanged_plan_is_not_rewritten():
    run = asyncio.run
    assert run(ledger.maybe_record(_pb(["A"]), datetime(2026, 12, 15, 8, 5, tzinfo=IST)))
    moved = _pb(["A"])
    moved["trades"][0]["price"] = 101.0  # price drift alone is not a new plan
    assert run(ledger.maybe_record(moved, datetime(2026, 12, 15, 8, 40, tzinfo=IST))) is None
    # a changed plan within 15 minutes of the last write waits; later it is written
    assert run(ledger.maybe_record(_pb(["A", "B"]), datetime(2026, 12, 15, 8, 10, tzinfo=IST))) is None
    assert run(ledger.maybe_record(_pb(["A", "B"]), datetime(2026, 12, 15, 8, 30, tzinfo=IST)))


def test_equity_grows_with_closed_trades(monkeypatch):
    async def fake_history(days=60):
        return {"days": [{"date": "2027-01-05", "trades": [{"status": "closed", "pnl_rs": 1000.0},
                                                           {"status": "live", "pnl_rs": 50.0}]},
                         {"date": "2027-01-04", "trades": [{"status": "closed", "pnl_rs": 234.5}]}]}
    monkeypatch.setattr(ledger, "history", fake_history)
    monkeypatch.setattr(ledger, "_equity_cache", None)
    monkeypatch.delenv("FIOS_CAPITAL_SINCE", raising=False)
    e = asyncio.run(ledger.equity(15000))
    assert {k: e[k] for k in ("start", "realised_pnl", "equity")} == {"start": 15000.0, "realised_pnl": 1234.5, "equity": 16234.5}
    # real balance typed in on 4 Jan: only later results are added
    monkeypatch.setenv("FIOS_CAPITAL_SINCE", "2027-01-04")
    monkeypatch.setattr(ledger, "_equity_cache", None)
    e = asyncio.run(ledger.equity(16000))
    assert e["equity"] == 17000.0 and e["since"] == "2027-01-04"


def test_rupee_pnl_uses_recorded_quantity():
    t = {**ledger._entry_from(_pb(["A"]))[0], "qty": 30}
    s = ledger.score_trade(t, [100, 101, 96, 97], None)
    assert s["pnl_rs"] == pytest.approx(30 * (100 - 97.047) - playbook.charges(3000), abs=0.06)
    assert s["placed"] and s["charges_rs"] == pytest.approx(playbook.charges(3000), abs=0.06)


def test_late_plan_is_scored_from_the_recording_price():
    r = asyncio.run(ledger.maybe_record(_pb(["A"]), datetime(2026, 12, 14, 9, 40, tzinfo=IST)))
    t = r["trades"][0]
    assert t["entry_at"] == "record" and t["ref_price"] == 100.0
    s = ledger.score_trade(t, [104, 105, 95, 98], None)  # opened 104, recorded at 100, closed 98
    assert s["entry"] == 100.0 and s["pnl_pct"] == pytest.approx(2.0 - 0.047 - _cost(100), abs=1e-3)


def test_rebuilt_plan_is_scored_from_the_open():
    run = asyncio.run
    now = datetime(2026, 12, 14, 11, 0, tzinfo=IST)
    assert run(ledger.needs_rebuild(now))
    r = run(ledger.maybe_record(_pb(["A"]), now, rebuilt=True))
    assert r["when"] == "rebuilt" and r["locked"] and "entry_at" not in r["trades"][0]
    assert r["locked_at"].startswith("08:45")
    assert not run(ledger.needs_rebuild(now))
    s = ledger.score_trade(r["trades"][0], [104, 105, 95, 98], None)
    assert s["entry"] == 104


def test_past_days_are_read_from_one_bundle(tmp_path, monkeypatch):
    run = asyncio.run
    for d in ("2026-12-01", "2026-12-02"):
        run(ledger._put(f"ledger/{d}.json", {"date": d, "recorded_at": "08:50", "when": "final", "trades": []}))
    assert [r["date"] for r in run(ledger._records(60))] == ["2026-12-01", "2026-12-02"]
    assert (tmp_path / "ledger" / "_bundle.json").exists()
    # a fresh instance: the day files are gone, the bundle alone serves them; the bundle is not a "day"
    (tmp_path / "ledger" / "2026-12-01.json").unlink()
    ledger._mem.clear(); ledger._bundles.clear(); ledger._list_cache.clear()
    reads = []
    real_get = ledger._get

    async def counting_get(path):
        reads.append(path)
        return await real_get(path)
    monkeypatch.setattr(ledger, "_get", counting_get)
    assert [r["date"] for r in run(ledger._records(60))] == ["2026-12-02"]  # 12-01 no longer listed
    assert reads == ["ledger/_bundle.json"]


def test_locked_record_keeps_the_fear_day_paper_basket():
    ledger._mem.clear()
    fp = {"active": True, "vix_pct": 0.9, "picks": [{"ticker": "B", "ref_price": 10.0}]}
    pb = {**_pb([]), "fear_paper": fp}
    r = asyncio.run(ledger.maybe_record(pb, datetime(2026, 12, 16, 8, 50, tzinfo=IST)))
    assert r["locked"] and r["trades"] == [] and r["fear_buys"] == fp["picks"] and r["fear_vix_pct"] == 0.9
    calm = asyncio.run(ledger.maybe_record({**_pb(["A"]), "fear_paper": {"active": False, "picks": []}},
                                   datetime(2026, 12, 17, 8, 50, tzinfo=IST)))
    assert "fear_buys" not in calm


def test_locked_today_reads_the_stored_record():
    run = asyncio.run
    day = datetime(2026, 12, 11, 8, 50, tzinfo=IST)
    assert run(ledger.locked_today(day)) is False
    run(ledger.maybe_record(_pb(["A"]), day))  # first look after 08:45 locks
    ledger._mem.clear()  # another instance: only the stored record says it is locked
    assert run(ledger.locked_today(day)) is True


@pytest.mark.parametrize("added, expect", [(11, "rebuilt"), (0, "live")])
def test_lock_on_a_cold_instance_waits_for_the_whole_day_of_news(monkeypatch, added, expect):
    """A cold instance has only part of the last 24h of GDELT. Before locking, FIOS finishes the backfill; if it
    had to add any, the locked list is rebuilt as of 08:45 (as the backtest builds it), not the partial live one."""
    from app.signals import pool, router, runner

    class FakeRunner:
        async def complete_gdelt(self):
            return added

    async def fake_build(snap, limit):
        return snap

    async def fake_snapshot(r, as_of):
        return {"src": "rebuilt"}

    async def no_observe(pb, rebuild):
        return None

    async def not_locked(now=None):
        return False

    async def no_rebuild(now=None):
        return False

    got = {}

    async def fake_record(pb, now=None, rebuilt=False):
        got.update(src=pb["src"], rebuilt=rebuilt)
        return pb

    monkeypatch.setattr(router, "get_runner", lambda: FakeRunner())
    monkeypatch.setattr(runner, "plan_snapshot", fake_snapshot)
    monkeypatch.setattr(router.playbook, "build", fake_build)
    monkeypatch.setattr(pool, "observe", no_observe)
    monkeypatch.setattr(ledger, "session_window", lambda now=None: "final")
    monkeypatch.setattr(ledger, "locked_today", not_locked)
    monkeypatch.setattr(ledger, "needs_rebuild", no_rebuild)
    monkeypatch.setattr(ledger, "maybe_record", fake_record)
    asyncio.run(router._record({"src": "live"}))
    assert got == {"src": expect, "rebuilt": expect == "rebuilt"}


def test_local_store_keeps_cloud_paths_as_folders(tmp_path):
    """Without a Blob token every file lives under the one store folder, at the same path as in the cloud."""
    run = asyncio.run
    run(ledger._put("pool/2026-12-11.json", {"a": 1}))
    run(ledger.put_bytes("minutes/1m/2026-12-11.json.gz", b"gz", "application/gzip"))
    run(ledger._put("jev/answers.json", {"k": 2}))
    assert (tmp_path / "minutes" / "1m" / "2026-12-11.json.gz").read_bytes() == b"gz"
    assert run(ledger._list("minutes/1m/")) == ["minutes/1m/2026-12-11.json.gz"]
    assert run(ledger._list("pool/")) == ["pool/2026-12-11.json"]
    assert run(ledger._get("jev/answers.json")) == {"k": 2}
    assert run(ledger._get("ledger/none.json")) is None
    assert not list(tmp_path.rglob("*.part"))


def test_history_import_copies_every_cloud_file_once(tmp_path, monkeypatch):
    from app.signals import history_import
    cloud = {"ledger/2026-12-11.json": b'{"date": "2026-12-11"}', "minutes/1m/2026-12-11.json.gz": b"gz",
             "pool/rule-2026-12.json": b"{}"}

    async def fake_list(prefix, tok=None):
        assert tok == "tok"
        return sorted(cloud)

    async def fake_get(path, tok=None):
        assert tok == "tok"
        return cloud[path]

    monkeypatch.setattr(ledger, "_list", fake_list)
    monkeypatch.setattr(ledger, "get_bytes", fake_get)
    (tmp_path / "pool").mkdir()
    (tmp_path / "pool" / "rule-2026-12.json").write_bytes(b'{"local": 1}')  # already here: kept, not overwritten
    assert asyncio.run(history_import.copy_all("tok")) == (2, 1)
    assert (tmp_path / "minutes" / "1m" / "2026-12-11.json.gz").read_bytes() == b"gz"
    assert (tmp_path / "pool" / "rule-2026-12.json").read_bytes() == b'{"local": 1}'
    assert asyncio.run(history_import.copy_all("tok")) == (0, 3)


def test_real_1515_exit_from_minute_bars():
    t = {**ledger._entry_from(_pb(["A"]))[0], "qty": 10}
    mins = {"exit": 96.5, "high": 101.0, "low": 95.0}
    s = ledger.score_trade(t, [100, 103, 95, 97], None, mins=mins)
    # the day's high (103) came after 15:15: up to 15:15 the stop (102) was never reached
    assert not s["stopped"] and s["exit"] == 96.5 and s["exit_how"] == "15:15"
    assert s["pnl_rs"] == pytest.approx(10 * 3.5 - playbook.charges(1000), abs=0.06)
    s = ledger.score_trade(t, [100, 103, 95, 97], None, mins={**mins, "high": 102.5})
    assert s["stopped"] and s["exit_how"] == "stop"


def test_exit_prices_from_saved_minutes():
    day = {"symbols": {"A.NS": [["09:15", 100, 101, 99, 100.5, 1], ["15:14", 98, 98.5, 97.5, 98.2, 1],
                                ["15:15", 98.1, 99, 98, 98.6, 1], ["15:20", 98.6, 104, 98.6, 103, 1]],
                       "B.NS": [["09:15", 50, 51, 49, 50.5, 1], ["15:13", 50, 50, 50, 49.9, 1]]}}
    e = minutes.exit_prices(day)
    # the 15:20 spike is after the exit; open/close stand in for a daily bar Yahoo drops
    assert e["A.NS"] == {"exit": 98.1, "high": 101, "low": 97.5, "open": 100, "close": 103}
    assert e["B.NS"]["exit"] == 49.9  # no 15:15 bar: the last close before it


def test_unplaced_order_is_scored_but_adds_no_rupees():
    t = {**ledger._entry_from(_pb(["A"]))[0], "qty": 0}
    s = ledger.score_trade(t, [100, 101, 96, 97], None)
    assert s["status"] == "closed" and not s["placed"] and "pnl_rs" not in s and "not placed" in s["why"]


def test_forward_check_verdicts():
    def tr(pct, book="rule"):
        return {"status": "closed", "side": -1, "horizon_days": 1, "book": book, "pnl_pct": pct, "win": pct > 0,
                "placed": True, "pnl_rs": pct * 10}
    few = [tr(0.5)] * 5
    assert ledger.forward_check(few, few)["rule"]["verdict"] == "early"
    good = [tr(1.5), tr(-1.2)] * 15
    c = ledger.forward_check(good, good)["rule"]
    assert c["verdict"] == "on_track" and c["trades"] == 30 and c["fill_rate"] == 1.0
    bad = [tr(-1.5), tr(-0.5), tr(0.3)] * 20
    assert ledger.forward_check(bad, bad)["rule"]["verdict"] == "review"
    assert ledger.forward_check(good, good, {"rule": {"on": True}})["rule"]["verdict"] == "stop"
    # the learner's fill rate counts limit orders that never filled
    lr = [tr(0.4, "learner")] * 7
    miss = [{**tr(0, "learner"), "status": "not_filled"}] * 3
    assert ledger.forward_check(lr, lr + miss)["learner"]["fill_rate"] == 0.7


def test_kept_out_orders_are_scored_beside_not_inside_the_strategy():
    from app.signals.ledger import if_placed, score_trade, signal_check
    t = {"ticker": "INDHOTEL", "side": -1, "qty": 10, "limit_price": 933.55, "horizon_days": 1,
         "plan": {"stop_pct": 2.5}}
    bar = [918.05, 920.05, 904.45, 907.65]
    assert score_trade(t, bar, None)["status"] == "not_filled"
    ip = if_placed(t, bar, None, None, {"exit": 907.65})
    assert ip["entry"] == 918.05 and ip["exit"] == 907.65 and ip["win"] and ip["pnl_pct"] > 1.0
    placed = score_trade({**t, "ticker": "X", "limit_price": None}, [100, 101, 98, 101], None, None, {"exit": 101})
    days = [{"date": "2026-12-15", "trades": [
        {**t, "status": "not_filled", "if_placed": ip},
        {**t, "book": "rule", "limit_price": None, "status": "skipped", "if_placed": ip},  # same stock: counted once
        {**placed, "ticker": "X"}]}]
    sig = signal_check(days)
    assert sig["orders"] == 2 and sig["right"] == 0.5
    assert sig["kept_out"]["orders"] == 2 and sig["kept_out"]["avg_pct"] > 1.0


def test_a_skip_stays_a_skip_when_yahoo_loses_the_day(monkeypatch):
    from app.signals import market, pool, runner
    run = asyncio.run
    ledger._mem.clear(); ledger._list_cache.clear(); pool._mem.clear()  # noqa: E702
    d = "2026-12-01"
    t = {"ticker": "INDHOTEL", "side": -1, "action": "SELL", "horizon_days": 1, "qty": 15, "book": "rule",
         "plan": {"stop_pct": 4.0}}
    run(ledger._put(f"ledger/{d}.json", {"date": d, "recorded_at": "08:50", "when": "final", "trades": [t]}))

    async def ohlc(sym, rng="3mo"):
        if sym == "^NSEI":
            return {"2026-11-30": [1, 1, 1, 100.0]}  # Yahoo lost the Nifty's bar for the day itself
        return {d: [919.0, 920.0, 904.0, 909.7]}

    async def no_minutes(day):
        return {}
    monkeypatch.setattr(market, "daily_ohlc", ohlc)
    monkeypatch.setattr(minutes, "exits", no_minutes)
    monkeypatch.setattr(runner, "market_status", lambda: {"open": False})

    def status():
        ledger._mem.clear(); ledger._list_cache.clear()  # noqa: E702
        return run(ledger.history(60))["days"][0]["trades"][0]["status"]
    assert status() == "unscored"  # nothing says whether the skip applied: not counted either way
    pool._mem[d] = {"date": d, "settled": True, "ngap": 0.0033}  # the gap the evening scoring froze
    assert status() == "skipped"


def test_minute_bars_stand_in_for_a_dropped_daily_bar():
    day = {"symbols": {"AXISBANK.NS": [["09:15", 1456.0, 1459.0, 1450.0, 1452.0], ["11:00", 1452.0, 1459.6, 1442.9, 1450.0],
                                        ["15:15", 1452.0, 1453.0, 1451.0, 1452.5], ["15:29", 1452.5, 1453.0, 1450.0, 1451.0]]}}
    m = minutes.exit_prices(day)["AXISBANK.NS"]
    assert m["open"] == 1456.0 and m["exit"] == 1452.0 and m["close"] == 1451.0 and m["high"] == 1459.6
