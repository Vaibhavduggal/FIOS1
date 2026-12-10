"""
Optional second opinion from Jev (TypeSafe AI's "System One" decision model).

The regex engine is fast and transparent but literal. Jev reads each market-relevant
headline and returns calibrated probabilities for a few atomic questions, which FIOS
uses to filter and weight events:

  moves_india   - will this plausibly move Indian stocks in the next 1-2 sessions?
  already_moved - does it just report a price move that already happened ("shares fell")?
  driver        - which of FIOS's drivers it is about (or none)
  direction     - for that driver: its up or down case

Off unless AI_GATEWAY_API_KEY (Vercel AI Gateway, model typesafe-ai/jev) or
TYPESAFE_API_KEY (direct) is set. Results are cached by headline, so each headline is
judged once. ~$0.042 per million input tokens: a day of FIOS headlines costs well under $0.01.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time

import httpx

from app.signals.drivers import DRIVER_BY_ID, DRIVERS

logger = logging.getLogger("fios.signals.jev")

GATEWAY_URL = "https://ai-gateway.vercel.sh/typesafe/v1/systemone"
DIRECT_URL = "https://api.typesafe.ai/v1/systemone"
MODEL = os.getenv("JEV_MODEL", "typesafe-ai/jev")
_cache: dict[str, tuple[float, dict]] = {}
_sem = asyncio.Semaphore(8)


def enabled() -> bool:
    return bool(os.getenv("AI_GATEWAY_API_KEY") or os.getenv("TYPESAFE_API_KEY"))


def _endpoint() -> tuple[str, str]:
    if os.getenv("AI_GATEWAY_API_KEY"):
        return GATEWAY_URL, os.environ["AI_GATEWAY_API_KEY"]
    return os.getenv("TYPESAFE_URL", DIRECT_URL), os.environ["TYPESAFE_API_KEY"]


def questions(driver_hint: str | None = None) -> dict:
    q = {
        "moves_india": {
            "type": "noul",
            "instructions": "Is this news likely to move prices of Indian listed stocks or Indian indices "
                            "(Nifty/Sensex) in the next one or two trading sessions?",
        },
        "already_moved": {
            "type": "noul",
            "instructions": "Does this headline mainly report a stock or market price move that has already "
                            "happened (e.g. 'shares fell 5%', 'Sensex ends higher') rather than new information?",
        },
        "driver": {
            "type": "choice",
            "instructions": "Which market driver is this news mainly about?",
            "criteria": {**{d.id: d.name for d in DRIVERS}, "company": "News about one specific company",
                         "none": "None of these / not market news"},
        },
    }
    d = DRIVER_BY_ID.get(driver_hint or "")
    if d and d.down_label:
        q["direction"] = {
            "type": "choice",
            "instructions": f"For '{d.name}', which way does this news push it?",
            "criteria": {"up": d.up_label, "down": d.down_label, "neither": "Neither / unclear"},
        }
    return q


async def judge(text: str, driver_hint: str | None = None, client: httpx.AsyncClient | None = None) -> dict | None:
    """Jev's answers for one headline, or None if disabled/failed."""
    if not enabled():
        return None
    key = f"{driver_hint}|{text[:300]}"
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 48 * 3600:
        return hit[1]
    url, api_key = _endpoint()
    body = {"model": MODEL, "state": text[:1500], "questions": questions(driver_hint)}
    own = client is None
    client = client or httpx.AsyncClient(timeout=10)
    try:
        async with _sem:
            r = await client.post(url, json=body, headers={"Authorization": f"Bearer {api_key}"})
        r.raise_for_status()
        ans = parse(r.json())
        _cache[key] = (time.time(), ans)
        return ans
    except Exception as e:  # noqa: BLE001
        logger.warning("Jev call failed: %s", e)
        return None
    finally:
        if own:
            await client.aclose()


def parse(resp: dict) -> dict:
    """Normalise TypeSafe's answer shapes (noul / boolean probability, choice) into plain values."""
    a = resp.get("answers", resp)
    out: dict = {}
    for k, v in a.items():
        if not isinstance(v, dict):
            out[k] = v
        elif "noul" in v or "probability" in v:
            out[k] = float(v.get("noul", v.get("probability")))
        elif "choice" in v:
            out[k] = v["choice"]
            out[f"{k}_confidence"] = float(v.get("confidence", 0) or 0)
            out[f"{k}_probabilities"] = v.get("probabilities")
        else:
            out[k] = v
    return out


def verdict(ans: dict | None, driver_id: str, direction: int) -> tuple[float, list[str]]:
    """Multiplier for an event hit given Jev's answers (1.0 = no change, 0 = drop)."""
    if not ans:
        return 1.0, []
    notes = []
    m = 1.0
    moves = ans.get("moves_india")
    if moves is not None and moves < 0.25:
        m *= 0.3
        notes.append(f"Jev: unlikely to move Indian stocks ({moves:.0%})")
    if (ans.get("already_moved") or 0) > 0.7:
        m *= 0.4
        notes.append("Jev: reports a move that already happened")
    drv = ans.get("driver")
    if drv and drv not in (driver_id, "company") and (ans.get("driver_confidence") or 0) > 0.6:
        m *= 0.5
        notes.append(f"Jev reads it as '{drv}', not '{driver_id}'")
    want = "up" if direction > 0 else "down"
    if ans.get("direction") in ("up", "down") and ans["direction"] != want and (ans.get("direction_confidence") or 0) > 0.6:
        m *= 0.3
        notes.append("Jev disagrees on direction")
    if moves is not None and moves > 0.75 and m == 1.0:
        m = 1.15
        notes.append(f"Jev confirms market-moving ({moves:.0%})")
    return m, notes
