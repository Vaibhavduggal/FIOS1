"""
Ask Jev about the headlines that actually drive FIOS signals in the cached backtest days.

Only the top headlines of events that reach a stock are judged (not every GDELT row), each
unique (headline, driver, direction) once, with a hard spending cap. Answers are cached in
cache/jev.json, so re-runs cost nothing.

Usage: python scripts/bt_jev.py [--dry] [--budget-usd 1.0] [--per-event 4]

Economical mode (--rows reports/bt_rows_X.csv --max-calls N): judge only what can change a trade. Days the
SELL 1D market filters block anyway (VIX percentile > 0.66 or Nifty gap > +0.3%) are skipped, and on the rest
only the events behind SELL candidates (|net| >= 0.15 without Jev) get their top --per-event headlines.
--max-calls is a hard cap on paid calls, whatever the token estimate says.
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


def trade_drivers(rows_csv: str, vix_max=0.66, gap_max=0.003, net_min=0.15) -> dict[str, set[str]]:
    """day -> lead drivers of SELL candidates on days the market filters allow trading (base rows, no Jev)."""
    import csv
    nf = json.loads((DAYS_DIR.parent / "prices" / "_NSEI.json").read_text())
    nd = sorted(nf)
    ngap = {d: nf[d][0] / nf[nd[i - 1]][3] - 1 for i, d in enumerate(nd) if i}
    out: dict[str, set[str]] = {}
    for r in csv.DictReader(open(rows_csv)):
        if r["variant"] != "base" or r["call_h1"] not in ("SELL", "STRONG SELL") or not r["net"]:
            continue
        if abs(float(r["net"])) < net_min or not r["vix_pct"] or float(r["vix_pct"]) > vix_max:
            continue
        if ngap.get(r["day"], 0) > gap_max:
            continue
        out.setdefault(r["day"], set()).add(r["lead_driver"])
    return out


def tradable_days(rows_csv: str, vix_max=0.66, gap_max=0.003) -> dict[str, None]:
    """day -> None (every event) for days the SELL 1D market filters allow (VIX pct, Nifty gap), as live."""
    import csv
    nf = json.loads((DAYS_DIR.parent / "prices" / "_NSEI.json").read_text())
    nd = sorted(nf)
    ngap = {d: nf[d][0] / nf[nd[i - 1]][3] - 1 for i, d in enumerate(nd) if i}
    out: dict[str, None] = {}
    for r in csv.DictReader(open(rows_csv)):
        if r["day"] in out or not r["vix_pct"]:
            continue
        if float(r["vix_pct"]) <= vix_max and ngap.get(r["day"], 9) <= gap_max:
            out[r["day"]] = None
    return out


def select(per_event: int, only: dict[str, set[str]] | None = None) -> dict[str, tuple[str, str, int]]:
    """key -> (text, driver, direction) for the headlines worth judging."""
    want: dict[str, tuple[str, str, int]] = {}
    for p in sorted(DAYS_DIR.glob("*.json.gz")):
        day = p.name[:10]
        if only is not None and day not in only:
            continue
        items = load_day(day) or []
        now = datetime.strptime(day + " 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST).astimezone(timezone.utc)
        events = build_events(items, now=now)
        live = set()
        for ev in events:
            expand_signals(ev, {}, {})
            if ev.signals and max(s["score"] for s in ev.signals) >= 0.1 and (
                    only is None or only[day] is None or ev.driver in only[day]):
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


async def run(todo: dict, cache: dict, budget: float, max_calls: int | None = None) -> None:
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
            hint = drv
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

        keys = list(todo.items())[:max_calls] if max_calls is not None else list(todo.items())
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
    ap.add_argument("--rows", help="base-variant rows CSV: economical selection (see module doc)")
    ap.add_argument("--max-calls", type=int, help="hard cap on paid Jev calls")
    ap.add_argument("--all-events", action="store_true",
                    help="with --rows: every event on the days the market filters allow (as live), not only SELL drivers")
    ap.add_argument("--any-day", action="store_true",
                    help="with --rows: SELL drivers on every day (the self-learning model has no VIX / gap filter)")
    ap.add_argument("--subset-to", help="write the selected answers already in the cache to this file and exit")
    a = ap.parse_args()
    only = (tradable_days(a.rows) if a.all_events else
            trade_drivers(a.rows, vix_max=9.0, gap_max=9.0) if a.any_day else trade_drivers(a.rows)) if a.rows else None
    if only is not None and (os.getenv("FIOS_BT_FROM") or os.getenv("FIOS_BT_TO")):
        lo, hi = os.getenv("FIOS_BT_FROM", ""), os.getenv("FIOS_BT_TO", "9999")
        only = {d: v for d, v in only.items() if lo <= d <= hi}
    want = select(a.per_event, only)
    cache = json.loads(JEV_CACHE.read_text()) if JEV_CACHE.exists() else {}
    todo = {k: v for k, v in want.items() if k not in cache}
    if a.subset_to:
        sub = {k: cache[k] for k in want if k in cache}
        Path(a.subset_to).write_text(json.dumps(sub))
        print(f"{len(want)} selected, {len(sub)} already answered -> {a.subset_to}", flush=True)
        return
    est = len(todo) * 380 / 1e6 * PRICE_PER_M
    print(f"{len(want)} headlines selected, {len(todo)} new, est. ${est:.3f} (cap ${a.budget_usd}, "
          f"max calls {a.max_calls})", flush=True)
    if not a.dry and todo:
        asyncio.run(run(todo, cache, a.budget_usd, a.max_calls))


if __name__ == "__main__":
    main()
