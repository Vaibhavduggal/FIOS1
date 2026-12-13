"""Satellite fire feed: every satellite is read, and a download with no detections is a failure, not 'all calm'."""

import asyncio

import httpx
import pytest

from app.signals import physical

HEADER = "latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,confidence,version,bright_ti5,frp,daynight\n"


def _client(body_for):
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=body_for(str(req.url)))))


def test_reads_every_satellite_and_region():
    seen = []

    def body(url):
        seen.append(url)
        return HEADER + "22.35,69.85,330,0.4,0.4,2026-12-13,0612,N,n,2.0NRT,290,5.1,D\n"

    async def go():
        async with _client(body) as c:
            return await physical.firms_points(c)

    pts = asyncio.run(go())
    assert len(seen) == len(physical.FIRMS_SATS) * len(physical.FIRMS_REGIONS)
    assert len(pts) == len(seen)
    assert not any("suomi" in u for u in seen)


def test_header_only_files_fail_the_thermal_feed():
    async def go():
        async with _client(lambda url: HEADER) as c:
            return await physical.thermal(c)

    with pytest.raises(RuntimeError):
        asyncio.run(go())


def test_local_runs_allow_slow_feeds(monkeypatch):
    monkeypatch.delenv("SIGNALS_SERVERLESS", raising=False)
    assert physical._feed_sec() >= 30
    monkeypatch.setenv("SIGNALS_SERVERLESS", "1")
    assert physical._feed_sec() == physical.FEED_SEC
