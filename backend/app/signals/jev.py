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

from app.signals.drivers import DRIVER_BY_ID

logger = logging.getLogger("fios.signals.jev")

GATEWAY_URL = "https://ai-gateway.vercel.sh/typesafe/v1/systemone"
DIRECT_URL = "https://api.typesafe.ai/v1/systemone"
GATEWAY_MODEL = "typesafe-ai/jev"
DIRECT_MODEL = "jev-latest"
_cache: dict[str, tuple[float, dict]] = {}
_sem = asyncio.Semaphore(8)
_bg: asyncio.Task | None = None  # background judging (always-on mode)


def enabled() -> bool:
    return bool(os.getenv("AI_GATEWAY_API_KEY") or os.getenv("TYPESAFE_API_KEY"))


def _endpoint() -> tuple[str, str, str]:
    """(url, key, model). The direct TypeSafe key wins: it is the one FIOS pays for."""
    if os.getenv("TYPESAFE_API_KEY"):
        return (os.getenv("TYPESAFE_URL", DIRECT_URL), os.environ["TYPESAFE_API_KEY"],
                os.getenv("JEV_MODEL", DIRECT_MODEL))
    return GATEWAY_URL, os.environ["AI_GATEWAY_API_KEY"], os.getenv("JEV_MODEL", GATEWAY_MODEL)


def questions(driver_hint: str | None = None) -> dict:
    """Small question set (~350 input tokens per headline) to keep cost near zero."""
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
    }
    if (driver_hint or "").startswith("company:"):
        from app.signals.universe import STOCK_BY_TICKER

        st = STOCK_BY_TICKER.get(driver_hint.split(":", 1)[1])
        if st:
            q["direction"] = {
                "type": "choice",
                "instructions": f"For the share price of {st.name} (India), is this news positive, negative or neither?",
                "criteria": {"up": "positive for the share price", "down": "negative for the share price",
                             "neither": "Neither / not about this company"},
            }
            q["material"] = {
                "type": "noul",
                "instructions": f"Is this material new information for {st.name}'s earnings or valuation "
                                "(results, orders, deals, regulation, management), not routine coverage?",
            }
        return q
    d = DRIVER_BY_ID.get(driver_hint or "")
    if d:
        q["on_topic"] = {
            "type": "noul",
            "instructions": f"Is this headline genuinely about '{d.name}' (not a passing mention or a different topic)?",
        }
        if d.down_label:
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
    url, api_key, model = _endpoint()
    body = {"model": model, "state": text[:600], "questions": questions(driver_hint)}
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
        logger.warning("Jev call failed: %s", str(e) or type(e).__name__)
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
    on = ans.get("on_topic")
    if on is not None and on < 0.3:
        m *= 0.4
        notes.append(f"Jev: not really about this driver ({on:.0%})")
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


def soft_weight(ans: dict | None, direction: int) -> float:
    """Continuous multiplier (0.1..~1.6) from Jev's probabilities, no hard thresholds."""
    if not ans:
        return 1.0
    w = 0.4 + 1.2 * float(ans.get("moves_india", 0.5))
    w *= 1 - 0.6 * float(ans.get("already_moved", 0))
    if ans.get("on_topic") is not None:
        w *= 0.5 + 0.5 * float(ans["on_topic"])
    probs = ans.get("direction_probabilities") or {}
    if probs:
        agree = float(probs.get("up" if direction > 0 else "down", 0))
        against = float(probs.get("down" if direction > 0 else "up", 0))
        w *= max(0.1, 1 + agree - 2 * against) / 1.5
    return max(0.0, w)


def direction_weight(ans: dict | None, direction: int) -> float:
    """soft_weight, but flips the hit (negative return) when Jev is confident the direction is reversed."""
    if not ans:
        return 1.0
    w = soft_weight(ans, direction)
    if ans.get("material") is not None:
        w *= 0.5 + float(ans["material"])
    probs = ans.get("direction_probabilities") or {}
    against = float(probs.get("down" if direction > 0 else "up", 0))
    if against >= 0.7:
        return -max(0.3, 0.4 + 1.2 * float(ans.get("moves_india", 0.5)))
    return w


def trade_questions(side: int, horizon: int) -> dict:
    move = "rise" if side > 0 else "fall"
    span = "by the close of the same trading day" if horizon <= 1 else f"over the next {horizon} trading days"
    return {"works": {"type": "noul",
                      "instructions": f"Given only the information in the state (no hindsight), will this stock "
                                      f"{move} relative to the Nifty 50 {span}?"}}


def trade_state(row: dict, headlines: list[str]) -> str:
    side = "BUY (long)" if row["side"] > 0 else "SELL (short)"
    lines = [f"Indian stock {row['name']} ({row['ticker']}, {row['sector']}). Proposed trade: {side}, "
             f"horizon {row['horizon']} day(s), entering at the market open.",
             f"News-signal score {row['net']:+.2f}; main driver: {row['driver']}.",
             f"Price move since the news, up to the open: {row['pre_pct']:+.2f}% "
             f"({row['pre_sig']:+.1f} daily volatilities in the signal's favour if positive).",
             f"Opening gap: {row['gap_pct']:+.2f}%. India VIX percentile over the past year: {row.get('vix_pct', 0.5):.0%}.",
             "Headlines behind the signal:"] + [f"- {h}" for h in headlines[:5]]
    return "\n".join(lines)


def _key(title: str, driver: str, direction: int) -> str:
    import hashlib

    return hashlib.sha1(f"{driver}|{direction}|{title[:300]}".encode()).hexdigest()[:20]


def select_headlines(items: list, now, per_event: int = 4) -> dict[str, tuple[str, str, int]]:
    """The few headlines per live event worth asking Jev about (same rule as the backtest)."""
    from app.signals.engine import HALF_LIFE_H, _age_h, build_events, detect, expand_signals

    live = set()
    for ev in build_events(items, now=now):
        expand_signals(ev, {}, {})
        if ev.signals and max(s["score"] for s in ev.signals) >= 0.1:
            live.add((ev.driver, ev.direction))
    scored: dict[tuple[str, int], list] = {}
    for it in items:
        if _age_h(it.published, now) > 24:
            continue
        for h in detect(it):
            if (h.driver, h.direction) in live:
                w = h.strength * it.credibility * 0.5 ** (_age_h(it.published, now) / HALF_LIFE_H)
                scored.setdefault((h.driver, h.direction), []).append((w, it.title))
    want = {}
    for (drv, dirn), lst in scored.items():
        seen = set()
        for _, title in sorted(lst, reverse=True):
            if title not in seen:
                seen.add(title)
                want[_key(title, drv, dirn)] = (title, drv, dirn)
            if len(seen) >= per_event:
                break
    return want


_answers: dict[str, dict] = {}
_store = {"loaded": False, "saved_at": 0.0, "saved_n": 0}
STORE_PATH = "jev/answers.json"
SAVE_EVERY = 7200  # Blob free plan: ~2,000 writes a month, so save Jev's answers at most every 2 h


async def _load_answers() -> None:
    """Jev's answers survive serverless restarts (Blob storage), so the same headline is never paid
    for twice and a cold instance scores with the same Jev weights as a warm one."""
    if _store["loaded"]:
        return
    _store["loaded"] = True
    try:
        from app.signals import ledger
        saved = await ledger._get(STORE_PATH) or {}
        for k, v in saved.items():
            _answers.setdefault(k, v)
        _store["saved_n"] = len(_answers)
    except Exception as e:  # noqa: BLE001
        logger.warning("Jev answer store unavailable: %s", str(e) or type(e).__name__)


async def _save_answers() -> None:
    import time as _t
    if len(_answers) <= _store["saved_n"] or _t.time() - _store["saved_at"] < SAVE_EVERY:
        return
    try:
        from app.signals import ledger
        keep = dict(list(_answers.items())[-3000:])
        await ledger._put(STORE_PATH, keep)
        _store["saved_at"], _store["saved_n"] = _t.time(), len(_answers)
    except Exception as e:  # noqa: BLE001
        logger.warning("Jev answer save failed: %s", str(e) or type(e).__name__)


def _mode(mode: str | None) -> str:
    """Explicit argument, then JEV_MODE, then the mode the backtest chose (rules.json jev_mode)."""
    if mode:
        return mode
    env = os.getenv("JEV_MODE")
    if env:
        return env
    try:
        from app.signals import rules
        return rules.config().get("jev_mode", "") or ""
    except Exception:  # noqa: BLE001
        return ""


async def judge_pending(items: list, now) -> int:
    """Ask Jev about the key headlines it hasn't judged yet. Each answer is kept the moment it
    arrives, so a refresh that runs out of time still keeps what Jev already said."""
    await _load_answers()
    want = select_headlines(items, now)
    _store["want"] = list(want)
    todo = [(k, v) for k, v in want.items() if k not in _answers][:400]  # cap per refresh
    if not todo:
        return 0
    got = 0
    sem = asyncio.Semaphore(16)
    async with httpx.AsyncClient(timeout=10) as client:
        async def one(k, t, d):
            nonlocal got
            async with sem:
                a = await judge(t, d, client)
            if a:
                _answers[k] = a
                got += 1
        try:
            await asyncio.gather(*[one(k, t, d) for k, (t, d, _) in todo])
        finally:
            await _save_answers()
    return got


def coverage() -> tuple[int, int]:
    """(judged, wanted): of the key headlines behind today's live events, how many Jev has answered.
    The backtest's edge comes almost entirely from Jev's weights, so this is worth watching."""
    want = _store.get("want") or []
    return sum(1 for k in want if k in _answers), len(want)


MIN_COVERAGE = 0.8  # no Jev, no trade: below this share of key headlines judged, FIOS shows no trades


def health(want: list[str] | None = None) -> dict:
    """Is Jev doing its job? on: a key is set and the tested rules use Jev weights; judged / wanted: key
    headlines behind the live events that Jev has answered. ok is False when Jev is off or under
    MIN_COVERAGE: the backtest's edge comes almost entirely from Jev's weights (scripts/bt_smarter.py R0),
    so without them FIOS does not trade."""
    used = _mode(None) in ("filter", "soft", "dir")
    on = enabled() and used
    keys = want if want is not None else (_store.get("want") or [])
    got = sum(1 for k in keys if k in _answers)
    ok = (not used) or (on and (not keys or got / len(keys) >= MIN_COVERAGE))
    return {"on": on, "judged": got, "wanted": len(keys), "ok": ok}


def cached_weigh(mode: str | None = None):
    """weigh(item, hit) from the answers already held (no new Jev calls), or None when Jev is off."""
    mode = _mode(mode)
    if not enabled() or mode not in ("filter", "soft", "dir"):
        return None

    def weigh(it, h):
        ans = _answers.get(_key(it.title, h.driver, h.direction))
        if not ans:
            return 1.0
        if mode == "filter":
            return verdict(ans, h.driver, h.direction)[0]
        if mode == "soft":
            return soft_weight(ans, h.direction)
        return direction_weight(ans, h.direction)
    return weigh


async def weigher(items: list, now, mode: str | None = None, budget_s: float = 9.0):
    """Judge the key headlines (cached) and return a weigh(item, hit) function for build_events.

    mode: 'filter' (hard thresholds), 'soft' (continuous), 'dir' (soft + flips misread directions).
    Returns None when Jev is off. Headlines Jev hasn't answered yet weigh 1.0.
    """
    mode = _mode(mode)
    if not enabled() or mode not in ("filter", "soft", "dir"):
        return None
    global _bg
    try:
        if os.getenv("SIGNALS_SERVERLESS") == "1":
            await asyncio.wait_for(judge_pending(items, now), timeout=budget_s)
        else:
            # Always-on mode: the judging keeps going in the background after the budget, so a refresh
            # never waits long for Jev; the next refresh (30 s later) uses whatever answers came in.
            if _bg is None or _bg.done():
                _bg = asyncio.create_task(judge_pending(items, now))
            await asyncio.wait_for(asyncio.shield(_bg), timeout=budget_s)
    except asyncio.TimeoutError:
        logger.info("Jev: time budget used; %d headlines judged so far", len(_answers))

    def weigh(it, h):
        ans = _answers.get(_key(it.title, h.driver, h.direction))
        if not ans:
            return 1.0
        if mode == "filter":
            return verdict(ans, h.driver, h.direction)[0]
        if mode == "soft":
            return soft_weight(ans, h.direction)
        return direction_weight(ans, h.direction)
    return weigh
