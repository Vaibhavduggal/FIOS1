"""
Ask Jev about the headlines that actually drive FIOS signals in the cached backtest days.

Only the top headlines of events that reach a stock are judged (not every GDELT row), each
unique (headline, driver, direction) once, with a hard spending cap. Answers are cached in
cache/jev.json, so re-runs cost nothing.

Usage: python scripts/bt_jev.py [--dry] [--budget-usd 1.0] [--per-event 4]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.signals import jev  # noqa: E402
from app.signals.engine import HALF_LIFE_H, _age_h, build_events, detect, expand_signals  # noqa: E402
from scripts.bt_collect import DAYS_DIR, IST, load_day  # noqa: E402
from scripts.bt_run import JEV_CACHE, jev_key  # noqa: E402

PRICE_PER_M = 0.042  # USD per million input tokens (output is free)


def select(per_event: int) -> dict[str, tuple[str, str, int]]:
    """key -> (text, driver, direction) for the headlines worth judging."""
    want: dict[str, tuple[str, str, int]] = {}
    for p in sorted(DAYS_DIR.glob("*.json.gz")):
        day = p.name[:10]
        items = load_day(day) or []
        now = datetime.strptime(day + " 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST).astimezone(timezone.utc)
        events = build_events(items, now=now)
        live = set()
        for ev in events:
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
        for (drv, dirn), lst in scored.items():
            seen = set()
            for _, title in sorted(lst, reverse=True):
                if title in seen:
                    continue
                seen.add(title)
                want[jev_key(title, drv, dirn)] = (title, drv, dirn)
                if len(seen) >= per_event:
                    break
    return want


async def run(todo: dict, cache: dict, budget: float) -> None:
    os.environ.setdefault("TYPESAFE_API_KEY", "proxyinjected")  # the network proxy adds the real key
    url, key, model = jev._endpoint()
    spent_tok = 0
    t0 = time.time()
    sem = asyncio.Semaphore(12)
    stop = False

    async with httpx.AsyncClient(timeout=30) as client:
        async def one(k, text, drv, dirn):
            nonlocal spent_tok, stop
            if stop:
                return
            hint = None if drv.startswith("company:") else drv
            body = {"model": model, "state": text[:600], "questions": jev.questions(hint)}
            async with sem:
                for attempt in range(3):
                    try:
                        r = await client.post(url, json=body, headers={"Authorization": f"Bearer {key}"})
                        if r.status_code == 429:
                            await asyncio.sleep(2 * (attempt + 1))
                            continue
                        r.raise_for_status()
                        js = r.json()
                        spent_tok += js.get("usage", {}).get("input_tokens", 400)
                        cache[k] = jev.parse(js)
                        break
                    except Exception as e:  # noqa: BLE001
                        if attempt == 2:
                            print("fail:", str(e)[:120], flush=True)
                        await asyncio.sleep(1)
            if spent_tok / 1e6 * PRICE_PER_M >= budget:
                stop = True

        keys = list(todo.items())
        for i in range(0, len(keys), 500):
            await asyncio.gather(*[one(k, *v) for k, v in keys[i:i + 500]])
            JEV_CACHE.write_text(json.dumps(cache))
            print(f"  {min(i+500, len(keys))}/{len(keys)} judged, {spent_tok/1e6:.2f}M tokens = "
                  f"${spent_tok/1e6*PRICE_PER_M:.3f} [{time.time()-t0:.0f}s]", flush=True)
            if stop:
                print("budget cap reached, stopping", flush=True)
                break


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--budget-usd", type=float, default=1.0)
    ap.add_argument("--per-event", type=int, default=4)
    a = ap.parse_args()
    want = select(a.per_event)
    cache = json.loads(JEV_CACHE.read_text()) if JEV_CACHE.exists() else {}
    todo = {k: v for k, v in want.items() if k not in cache}
    est = len(todo) * 380 / 1e6 * PRICE_PER_M
    print(f"{len(want)} headlines selected, {len(todo)} new, est. ${est:.3f} (cap ${a.budget_usd})", flush=True)
    if not a.dry and todo:
        asyncio.run(run(todo, cache, a.budget_usd))


if __name__ == "__main__":
    main()
