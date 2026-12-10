"""Can FIOS make money from news that breaks DURING market hours?

For the last ~60 sessions (Yahoo keeps 5-minute bars that long), every 15 minutes from 09:30 to 14:45 IST
the FIOS engine is rebuilt from only the news published by then (GDELT, Jev-weighted headlines, as live).
A FRESH signal = a stock whose signal crosses the 0.3 floor, flips side, or jumps by 0.3+ since the last
look. The trader sees it, and 5 minutes later enters at the market (next 5-minute bar's open), then
squares off at 15:15. Outcomes in the signal's direction, after ~0.16% costs (no auction: slippage both
sides). Rows go to reports/bt_intraday_rows.csv; the analysis prints what (if anything) works.
"""
from __future__ import annotations

import csv
import os
import json
import math
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))
from bt_run import _detect_cache, make_jev_weigh  # noqa: E402  (also caches engine.detect per item)
from bt_collect import IST, load_day  # noqa: E402
from app.signals.engine import build_events, expand_signals, stock_board  # noqa: E402
from app.signals.universe import NOT_INTRADAY, STOCK_BY_TICKER  # noqa: E402

COST = 0.0016
DELAY_MIN = int(__import__("os").getenv("DELAY_MIN", "5"))
FLOOR, JUMP = 0.3, 0.3


def bars(sym: str) -> dict[str, list]:
    """date -> list of [ts, o, h, l, c] (IST session bars)."""
    f = ROOT / "cache/intraday" / f"{sym.replace('^', '_')}.json"
    out: dict[str, list] = {}
    if not f.exists():
        return out
    for b in json.loads(f.read_text()):
        d = datetime.fromtimestamp(b[0], IST).strftime("%Y-%m-%d")
        out.setdefault(d, []).append(b)
    return out


def main() -> None:
    t0 = time.time()
    nifty = bars("^NSEI")
    days = sorted(nifty)
    news_days = sorted(p.name[:10] for p in (ROOT / "cache/gdelt_days").glob("*.json.gz"))
    nxt = {news_days[i]: news_days[i + 1] for i in range(len(news_days) - 1)}
    weighers, _ = make_jev_weigh()
    weigh = weighers["jevsoft"]
    daily = {}
    px_cache: dict[str, dict] = {}
    vix = json.loads((ROOT / "cache/prices/_INDIAVIX.json").read_text())
    vdays = sorted(vix)
    rows = []
    for day in days:
        if day not in nxt:
            continue
        _detect_cache.clear()
        pre = load_day(day) or []
        sess_end = datetime.strptime(day + " 15:30", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        intra = [i for i in (load_day(nxt[day]) or []) if i.published and i.published <= sess_end]
        items = pre + intra
        items.sort(key=lambda i: i.published)
        vh = [vix[d][3] for d in vdays if d < day][-250:]
        vix_pct = float(np.mean(np.array(vh) <= vh[-1])) if vh else None
        prev_net: dict[str, float] = {}
        slot = datetime.strptime(day + " 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        while slot <= datetime.strptime(day + " 14:45", "%Y-%m-%d %H:%M").replace(tzinfo=IST):
            known = [i for i in items if i.published <= slot]
            events = build_events(known, now=slot.astimezone(timezone.utc), weigh=weigh, half_life_h=4.0)
            for ev in events:
                expand_signals(ev, {}, {})
            ev_by = {e.id: e for e in events}
            board = {b["ticker"]: b for b in stock_board(events, limit=400)}
            if slot.strftime("%H:%M") != "09:15":
                for tk, b in board.items():
                    st = STOCK_BY_TICKER.get(tk)
                    if not st or tk in NOT_INTRADAY:
                        continue
                    n, p = b["net"], prev_net.get(tk, 0.0)
                    fresh = abs(n) >= FLOOR and (abs(p) < FLOOR or (n > 0) != (p > 0) or abs(n) - abs(p) >= JUMP)
                    if not fresh:
                        continue
                    if st.yahoo not in px_cache:
                        px_cache[st.yahoo] = bars(st.yahoo)
                    bl = px_cache[st.yahoo].get(day) or []
                    entry_t = (slot + timedelta(minutes=DELAY_MIN)).timestamp()
                    after = [x for x in bl if x[0] >= entry_t]
                    before = [x for x in bl if x[0] < entry_t]
                    if len(after) < 3 or not before:
                        continue
                    exit_bars = [x for x in after if datetime.fromtimestamp(x[0], IST).strftime("%H:%M") <= "15:10"]
                    if not exit_bars:
                        continue
                    s = 1 if n > 0 else -1
                    e = after[0][1]
                    c = exit_bars[-1][4]
                    hi = max(x[2] for x in exit_bars)
                    lo = min(x[3] for x in exit_bars)
                    day_open = bl[0][1]
                    m30 = [x for x in before if x[0] >= entry_t - 35 * 60]
                    lead = ev_by.get(b["events"][0]["event_id"])
                    rows.append({
                        "day": day, "slot": slot.strftime("%H:%M"), "ticker": tk, "side": s, "net": round(n, 3),
                        "prev_net": round(p, 3), "kind": b["events"][0]["kind"],
                        "driver": b["events"][0]["label"].split(":")[0],
                        "lead_age_min": round((slot - lead.first_seen.astimezone(IST)).total_seconds() / 60) if lead and lead.first_seen else None,
                        "n_items": len(lead.items) if lead else None,
                        "moved_since_open": round(s * (e / day_open - 1), 5),
                        "moved_30m": round(s * (e / m30[0][1] - 1), 5) if m30 else None,
                        "ret": s * (c / e - 1) - COST, "adverse": (hi / e - 1) if s < 0 else (1 - lo / e),
                        "vix_pct": round(vix_pct, 3) if vix_pct is not None else None,
                        "price": e, "headline": (lead.items[0]["title"] if lead and lead.items else "")[:140],
                    })
            prev_net = {tk: b["net"] for tk, b in board.items()}
            slot += timedelta(minutes=15)
        print(f"{day}: {len(rows)} signals so far [{time.time() - t0:.0f}s]", flush=True)
    dest = ROOT / f"reports/bt_intraday_rows{os.getenv('ROWS_SUFFIX', '')}.csv"
    with open(dest, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"wrote {len(rows)} rows")


def tstat_days(rs: list[tuple[str, float]]) -> tuple[float, int, int]:
    by: dict[str, list[float]] = {}
    for d, r in rs:
        by.setdefault(d, []).append(r)
    x = np.array([np.mean(v) for v in by.values()])
    if len(x) < 3 or x.std(ddof=1) == 0:
        return 0.0, len(x), len(rs)
    return float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x)))), len(x), len(rs)


if __name__ == "__main__":
    main()
