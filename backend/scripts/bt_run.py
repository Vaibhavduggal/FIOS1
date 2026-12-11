"""
Phase 2 of the long backtest: replay cached GDELT days through FIOS and record every
stock signal with the features the call rules use and what the stock actually did.

No look-ahead: events are built as of D 09:15 IST, price history ends at the close of D-1,
the entry is the open of D (the first price you can actually trade at), and every feature is
known at the open.

Variants of the news layer (each gives its own board + Monte Carlo calls):
  base   live engine as it is (4h recency half-life)
  hl2    faster fade of older stories (2h half-life)
  hl8    slower fade (8h)
  jev    Jev-weighted headlines (needs cache/jev.json from scripts/bt_jev.py)

Output: reports/bt_rows.csv (one row per stock-day-variant).
Usage: python scripts/bt_run.py [variants=base,hl2,hl8,jev]
"""

from __future__ import annotations

import asyncio
import bisect
import csv
import hashlib
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.signals import engine, jev, montecarlo  # noqa: E402
from app.signals.engine import build_events, expand_signals, stock_board  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER, STOCKS  # noqa: E402
from scripts.bt_collect import BT_FROM, BT_TO, CACHE, DAYS_DIR, HEADERS, IST, load_day, ohlc  # noqa: E402

JEV_CACHE = CACHE / "jev.json"


def jev_key(title: str, driver: str, direction: int) -> str:
    return hashlib.sha1(f"{driver}|{direction}|{title[:300]}".encode()).hexdigest()[:20]


def make_jev_weigh():
    answers = json.loads(JEV_CACHE.read_text()) if JEV_CACHE.exists() else {}

    def weigh(it, h):
        ans = answers.get(jev_key(it.title, h.driver, h.direction))
        if not ans:
            return 1.0
        return jev.verdict(ans, h.driver, h.direction)[0]

    def weigh_soft(it, h):
        ans = answers.get(jev_key(it.title, h.driver, h.direction))
        return jev.soft_weight(ans, h.direction) if ans else 1.0

    def weigh_dir(it, h):
        ans = answers.get(jev_key(it.title, h.driver, h.direction))
        return jev.direction_weight(ans, h.direction) if ans else 1.0
    return {"jev": weigh, "jevsoft": weigh_soft, "jevdir": weigh_dir}, len(answers)


def lead_feats(ev, now, answers) -> dict:
    """World Monitor-style features of the lead event: velocity (share of its stories in the last
    3h), convergence (publishers), confidence, and Jev's average materiality of its headlines."""
    if not ev:
        return {}
    ts = [datetime.fromisoformat(i["published"]) for i in ev.items]
    recent = sum(1 for t in ts if (now - t).total_seconds() <= 3 * 3600)
    moves = []
    for i in ev.items[:6]:
        a = answers.get(jev_key(i["title"], ev.driver, ev.direction))
        if a and a.get("moves_india") is not None:
            moves.append(a["moves_india"])
    return {"velocity": round(recent / max(1, len(ts)), 3), "publishers": ev.sources, "n_items": len(ev.items),
            "lead_conf": round(ev.confidence, 3), "lead_int": round(ev.intensity, 3),
            "jev_moves": round(sum(moves) / len(moves), 3) if moves else None,
            "lead_driver": ev.driver}


VARIANTS = {"base": (None, 4.0), "hl2": (None, 2.0), "hl8": (None, 8.0), "jev": ("jev", 4.0),
            "jevsoft": ("jevsoft", 4.0), "jevdir": ("jevdir", 4.0)}


async def load_prices() -> dict[str, dict]:
    async with httpx.AsyncClient(headers=HEADERS, timeout=30, follow_redirects=True) as client:
        sem = asyncio.Semaphore(4)

        async def one(sym):
            async with sem:
                return sym, await ohlc(client, sym)
        syms = ["^NSEI", "^INDIAVIX"] + [s.yahoo for s in STOCKS]
        return dict(await asyncio.gather(*[one(s) for s in syms]))


_detect_raw = engine.detect
_detect_cache: dict[int, list] = {}


def _detect_cached(it):
    k = id(it)
    if k not in _detect_cache:
        _detect_cache[k] = _detect_raw(it)
    return _detect_cache[k]


engine.detect = _detect_cached  # same answers, computed once per item per day across all variants


def main(variants: list[str]) -> None:
    t0 = time.time()
    prices = asyncio.run(load_prices())
    nifty, vix = prices["^NSEI"], prices["^INDIAVIX"]
    days_all = sorted(nifty)
    idx = {d: i for i, d in enumerate(days_all)}
    test_days = sorted(p.name[:10] for p in DAYS_DIR.glob("*.json.gz"))
    if BT_FROM:
        test_days = [d for d in test_days if BT_FROM <= d <= (BT_TO or "9999")]
    print(f"{len(test_days)} cached days, prices for {sum(1 for v in prices.values() if v)} symbols", flush=True)
    vix_days = sorted(vix)
    weighers, n_jev = make_jev_weigh()
    jev_answers = json.loads(JEV_CACHE.read_text()) if JEV_CACHE.exists() else {}
    if any(v.startswith("jev") for v in variants):
        print(f"jev answers cached: {n_jev}", flush=True)

    out_rows: list[dict] = []
    prev_ev: dict[str, dict[str, float]] = {}  # variant -> event id -> intensity, previous day
    for k, day in enumerate(test_days):
        _detect_cache.clear()
        items = load_day(day)
        i = idx.get(day)
        if not items or i is None or i < 1:
            continue
        prev = days_all[i - 1]
        d5 = days_all[i + 4] if i + 4 < len(days_all) else None
        now = datetime.strptime(day + " 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST).astimezone(timezone.utc)
        n_o, _, _, n_c = nifty[day]
        n_pc = nifty[prev][3]
        nifty_px = [nifty[d][3] for d in days_all[max(0, i - 21):i]]
        nifty_tr5 = nifty_px[-1] / nifty_px[-6] - 1 if len(nifty_px) >= 6 else 0.0
        nifty_tr20 = nifty_px[-1] / nifty_px[0] - 1 if nifty_px else 0.0
        vi = bisect.bisect_left(vix_days, day)  # vix days strictly before D
        vhist = [vix[d][3] for d in vix_days[max(0, vi - 250):vi]]
        vix_now = vhist[-1] if vhist else None
        vix_pct = float(np.mean(np.array(vhist) <= vix_now)) if vhist else None

        for var in variants:
            weigh_kind, hl = VARIANTS[var]
            events = build_events(items, now=now, weigh=weighers.get(weigh_kind) if weigh_kind else None, half_life_h=hl)
            for ev in events:
                expand_signals(ev, {}, {})
            ev_by_id = {e.id: e for e in events}
            board = stock_board(events, limit=400)
            pe = prev_ev.get(var, {})
            for b in board:
                st = STOCK_BY_TICKER.get(b["ticker"])
                if not st:
                    continue
                p = prices.get(st.yahoo) or {}
                if day not in p or prev not in p:
                    continue
                hist = [d for d in days_all[:i] if d in p]
                if len(hist) < 150:
                    continue
                px = np.array([p[d][3] for d in hist[-500:]])
                o, hi, lo, c = p[day]
                pc = p[prev][3]
                r = np.diff(np.log(px))
                sig_d = float(np.sqrt(0.7 * np.var(r[-20:]) + 0.3 * np.var(r)))
                s = 1 if b["net"] > 0 else -1
                # reaction since the lead event first appeared, up to the open of D
                lead = ev_by_id.get(b["events"][0]["event_id"])
                fs = lead.first_seen.astimezone(IST) if lead and lead.first_seen else now
                ref_day = None
                for d in reversed(hist):
                    close_ts = datetime.strptime(d + " 15:30", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
                    if close_ts <= fs:
                        ref_day = d
                        break
                ref = p[ref_day][3] if ref_day else pc
                pre = math.log(o / ref)
                gap = math.log(o / pc)
                tot = sum(abs(e["score"]) for e in b["events"]) or 1
                stale = sum(abs(e["score"]) for e in b["events"]
                            if pe.get(e["event_id"], 0) >= 0.5 * (ev_by_id[e["event_id"]].intensity or 1)) / tot
                row = {
                    "day": day, "variant": var, "ticker": b["ticker"], "sector": st.sector,
                    "net": b["net"], "conf": round(b["confidence"], 3), "conflicted": int(b["conflicted"]),
                    "n_events": len(b["events"]), "driver": b["events"][0]["label"].split(":")[0],
                    "kind": b["events"][0]["kind"], "sigma_d": round(sig_d, 5),
                    "pre_sig": round(s * pre / sig_d, 3), "gap_sig": round(s * gap / sig_d, 3),
                    "lead_age_h": round((now - lead.first_seen).total_seconds() / 3600, 1) if lead and lead.first_seen else None,
                    "stale": round(stale, 3),
                    **lead_feats(lead, now, jev_answers), "vix": vix_now, "vix_pct": round(vix_pct, 3) if vix_pct is not None else None,
                    "nifty_tr5": round(nifty_tr5, 4), "nifty_tr20": round(nifty_tr20, 4),
                    # outcomes (raw and vs Nifty); entry = open of D
                    "r_oc": c / o - 1, "x_oc": (c / o - 1) - (n_c / n_o - 1),
                    "r_cc": c / pc - 1, "x_cc": (c / pc - 1) - (n_c / n_pc - 1),
                    "hi_oc": hi / o - 1, "lo_oc": lo / o - 1,
                }
                if d5 and d5 in p and d5 in nifty:
                    row["r_5d"] = p[d5][3] / o - 1
                    row["x_5d"] = row["r_5d"] - (nifty[d5][3] / n_o - 1)
                if abs(b["net"]) >= 0.15:
                    sig = {**b, "reaction_pct": pre * 100}
                    for h in (1, 5):
                        seed = int(hashlib.sha1(f"{day}{b['ticker']}{h}".encode()).hexdigest()[:8], 16)
                        res = montecarlo.evaluate(px, sig, h, 3000, seed, spot=o)
                        row[f"call_h{h}"] = res["action"]
                        row[f"pup_h{h}"] = res["p_up_model"]  # raw model odds (display calibration is fit on these)
                        row[f"edge_h{h}"] = res["edge_sigma"]
                    if var == "base" and any("BUY" in row[f"call_h{h}"] or "SELL" in row[f"call_h{h}"] for h in (1, 5)):
                        heads = []
                        for e in b["events"][:3]:
                            ev = ev_by_id.get(e["event_id"])
                            heads += [x["title"] for x in (ev.items[:2] if ev else [])]
                        row["name"] = st.name
                        row["headlines"] = " || ".join(dict.fromkeys(heads))
                        row["pre_pct"] = round(pre * 100, 2)
                        row["gap_pct"] = round(gap * 100, 2)
                else:
                    row["call_h1"] = row["call_h5"] = "HOLD"
                out_rows.append(row)
            prev_ev[var] = {e.id: e.intensity for e in events}
        if k % 10 == 0:
            print(f"  {day} [{k+1}/{len(test_days)}] rows {len(out_rows)} [{time.time()-t0:.0f}s]", flush=True)

    import os
    dest = ROOT / "reports" / os.getenv("FIOS_BT_ROWS", "bt_rows.csv")
    with open(dest, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=sorted({k for r in out_rows for k in r}))
        w.writeheader()
        w.writerows(out_rows)
    print(f"wrote {len(out_rows)} rows to {dest} in {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main(sys.argv[1].split(",") if len(sys.argv) > 1 else ["base", "hl2", "hl8", "jev", "jevsoft", "jevdir"])
