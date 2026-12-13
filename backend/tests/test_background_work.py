"""Always-on mode: slow work (Jev judging, GDELT catch-up) must not hold up a refresh."""
import asyncio
import time
from datetime import datetime, timezone

from app.signals import jev


def test_jev_keeps_judging_after_the_refresh_moves_on(monkeypatch):
    monkeypatch.delenv("SIGNALS_SERVERLESS", raising=False)
    monkeypatch.setattr(jev, "enabled", lambda: True)
    monkeypatch.setattr(jev, "_bg", None)
    done = []

    async def slow_judge(items, now):
        await asyncio.sleep(0.5)
        done.append(1)
        return 1

    monkeypatch.setattr(jev, "judge_pending", slow_judge)

    async def go():
        t0 = time.time()
        w = await jev.weigher([], datetime.now(timezone.utc), mode="soft", budget_s=0.05)
        waited = time.time() - t0
        assert w is not None and waited < 0.3 and not done  # the refresh did not wait
        await asyncio.sleep(0.6)
        assert done == [1]  # ...but the judging finished in the background
        again = await jev.weigher([], datetime.now(timezone.utc), mode="soft", budget_s=0.05)
        assert again is not None

    asyncio.run(go())


def test_serverless_still_cuts_jev_off_at_the_budget(monkeypatch):
    monkeypatch.setenv("SIGNALS_SERVERLESS", "1")
    monkeypatch.setattr(jev, "enabled", lambda: True)
    done = []

    async def slow_judge(items, now):
        await asyncio.sleep(0.3)
        done.append(1)

    monkeypatch.setattr(jev, "judge_pending", slow_judge)

    async def go():
        await jev.weigher([], datetime.now(timezone.utc), mode="soft", budget_s=0.05)
        await asyncio.sleep(0.4)
        assert not done  # cancelled, as before (a serverless function can't keep working)

    asyncio.run(go())


def test_polymarket_blocked_by_isp_is_skipped_not_failed(monkeypatch):
    import httpx

    from app.signals import intel

    calls = []

    async def ok(c):
        return [], []

    async def blocked_get(self, url, **kw):
        calls.append(url)
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(intel, "quakes", ok)
    monkeypatch.setattr(intel, "military", ok)
    monkeypatch.setattr(intel, "positioning", ok)
    monkeypatch.setattr(httpx.AsyncClient, "get", blocked_get)
    monkeypatch.setitem(intel._blocked, "until", 0.0)
    intel._cache.clear()
    out = asyncio.run(intel.fetch_all())
    assert out["status"]["prediction"]["ok"] is None and "internet provider" in out["status"]["prediction"]["detail"]
    assert all(out["status"][k]["ok"] for k in ("quakes", "military", "positioning"))
    intel._cache.clear()
    asyncio.run(intel.fetch_all())  # within the back-off: not asked again
    assert len(calls) == 1
    intel._cache.clear()
