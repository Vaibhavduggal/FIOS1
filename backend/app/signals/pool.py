"""The candidate pool: every SELL 1D trade FIOS could have taken each day, and what it would have made.

Each trading day, at the lock (08:45 IST, or rebuilt as of 08:45 when nobody looked), FIOS writes down
every stock its news model calls SELL for the day - the ones it trades, the ones a filter blocked,
the ones cut by the top-k limit - with the features the rule uses. During the session, stocks that
only qualify on news after the lock are added as "post-lock" candidates with the price at the time.
After the close every candidate is scored (open -> close; post-lock: noted price -> close).

Learning: at the start of each month FIOS re-picks its SELL 1D rule (signal floor, top-k, VIX and
Nifty filters) on all scored days before that month - the backtest year (data/pool_seed.json) plus
every live day since - by the same day-clustered t-stat as scripts/bt_walkforward.py. That monthly
re-pick is exactly the process that earned +0.076%/day on months it had not seen (t 2.01), so the
live rule keeps tracking what works without anyone editing code. The rule only changes once a month,
never on a single day's result.

Background learning (scripts/sim_learning.py, scripts/stress_learning.py): after every close the result of
every candidate updates a track record per sector. When the "learner" is on, the day's SELL calls are
ranked by news velocity x (1 + tilt), tilt = the sector's shrunk past average / 0.5%, clipped to +-1: a
gentle re-ranking that never removes a call, never adds one, never touches the filters. A frozen copy (the
plain velocity ranking) runs alongside on paper. On the first visit of each month the learner is switched on
only if it beat the frozen copy over the previous 60 trading days; within a month it is switched off if it
falls 2.5% behind (never happened in the backtest). Backtest Mar-Dec 2026: +0.103%/day vs +0.084%, and
learning from shuffled results did not come close (300 runs, p < 0.004).
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path

from app.signals import ledger, market, tradingdays
from app.signals.universe import NOT_INTRADAY, STOCK_BY_TICKER

logger = logging.getLogger("fios.pool")

COST = 0.00136  # as in scripts/bt_walkforward.py
GRID = {"min_net": [0.3, 0.5], "k": [3, 5, 99], "vix": [None, 0.5, 0.66, 0.8],
        "ngap": [None, 0.0, 0.003], "trend": [None, 0.0, 0.01]}
CANDS = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
K_CAP = 5  # a small account splits its buying power across at most 5 shorts (trader_sim k_cap)
POST_GAP = 900
_SEED_PATH = Path(__file__).with_name("data") / "pool_seed.json"

_seed: dict | None = None
_mem: dict[str, dict] = {}
_rule: dict[str, dict] = {}
_last_post: dict[str, float] = {}
_rule_miss: dict[str, float] = {}
_summary: tuple[float, dict] | None = None


def seed() -> dict:
    global _seed
    if _seed is None:
        try:
            _seed = json.loads(_SEED_PATH.read_text())
        except Exception:  # noqa: BLE001
            _seed = {"days": {}}
    return _seed


# ───────────────────────── the rule-picking process (pure) ─────────────────────────

def day_return(d: dict, p: dict) -> float:
    """Average after-cost return of the day's shorts under rule p; 0 when the rule trades nothing."""
    c = d.get("cands") or []
    if not c:
        return 0.0
    if p["vix"] is not None and d.get("vix_pct") is not None and d["vix_pct"] > p["vix"]:
        return 0.0
    if p["ngap"] is not None and d.get("ngap") is not None and d["ngap"] > p["ngap"]:
        return 0.0
    if p["trend"] is not None and d.get("nifty_tr5") is not None and d["nifty_tr5"] > p["trend"]:
        return 0.0
    sel = [x for x in c if abs(x["net"]) >= p["min_net"] and x.get("r_oc") is not None]
    sel = sorted(sel, key=lambda x: -(x.get("vel") or 0))[:p["k"]]
    if not sel:
        return 0.0
    return sum(-x["r_oc"] - COST for x in sel) / len(sel)


def tstat(x: list[float]) -> float:
    n = len(x)
    if n < 3:
        return 0.0
    m = sum(x) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in x) / (n - 1))
    return m / (sd / math.sqrt(n)) if sd > 0 else 0.0


def pick(days: dict[str, dict], before: str | None = None) -> dict:
    """Best rule on all days before `before` (YYYY-MM or YYYY-MM-DD; None = all days)."""
    use = [days[d] for d in sorted(days) if before is None or d < before]
    best, best_key, best_ser = None, None, None
    for p in CANDS:
        ser = [day_return(d, p) for d in use]
        key = (round(tstat(ser), 6), -p["k"])
        if best_key is None or key > best_key:
            best, best_key, best_ser = p, key, ser
    traded = [x for x in best_ser or [] if x != 0]
    return {"rule": best, "past_t": round(best_key[0], 2) if best_key else 0.0, "days": len(use),
            "traded_days": len(traded),
            "avg_day_pct": round(sum(best_ser) / len(best_ser) * 100, 3) if best_ser else None}


# ───────────────────────── live recording ─────────────────────────

def _cand(r: dict) -> dict:
    lx = r.get("learn")
    extra = {"lx": {k: (round(v, 5) if isinstance(v, float) else v) for k, v in lx.items()}} if lx else {}
    if r.get("learner"):
        extra["lp"] = r["learner"]
    return {"t": r["ticker"], "net": round(r["signal"]["net"], 3), "vel": r["features"].get("velocity"), **extra,
            "ref": r.get("price"), "tradable": r.get("tradable"),
            "why": (r.get("blocked_by") or [None])[0]}


def _sell_1d(pb: dict, floor: float = 0.0) -> list[dict]:
    return [r for r in pb.get("all_calls", []) if r.get("horizon_days") == 1 and "SELL" in r.get("action", "")
            and abs(r["signal"]["net"]) >= floor]


async def _load(day: str) -> dict | None:
    if day in _mem:
        return _mem[day]
    try:
        rec = await ledger.get_day("pool/", day, final=lambda r: bool(r.get("settled")))
    except Exception as e:  # noqa: BLE001
        logger.warning("pool read failed: %s", str(e) or type(e).__name__)
        raise
    if rec:
        _mem[day] = rec
    return rec


async def observe(pb: dict, rebuild=None, now: datetime | None = None) -> None:
    """Record today's candidates at the lock, then post-lock candidates during the session.
    rebuild: async () -> playbook as of 08:45, used when the first look comes after 09:15."""
    now = now or datetime.now(timezone.utc)
    win = ledger.session_window(now)
    if win not in ("final", "late"):
        return
    t = now.astimezone(ledger.IST)
    day = t.strftime("%Y-%m-%d")
    try:
        rec = await _load(day)
    except Exception:  # noqa: BLE001
        return
    if rec is None:
        src = pb if win == "final" else (await rebuild() if rebuild else None)
        if not src:
            return
        ctx = src.get("context") or {}
        jev_ok = (src.get("jev") or {}).get("ok", True)
        # without Jev the candidates are built from unweighted news, unlike every day the rule was chosen on:
        # keep the day (with no candidates) so the learning never mixes the two
        rec = {"date": day, "recorded_at": t.strftime("%H:%M"), "rebuilt": win == "late",
               "vix_pct": ctx.get("vix_pct"), "nifty_tr5": ctx.get("nifty_tr5"),
               "cands": [_cand(r) for r in _sell_1d(src)] if jev_ok else [], "no_jev": not jev_ok,
               "post": [], "settled": False}
        await ledger._put(f"pool/{day}.json", rec)
        _mem[day] = rec
        return
    if win != "late" or (t.hour, t.minute) >= (15, 0) or not (pb.get("market") or {}).get("open"):
        return
    seen = {c["t"] for c in rec["cands"]} | {c["t"] for c in rec.get("post", [])}
    if rec.get("no_jev"):
        return
    new = [r for r in _sell_1d(pb, 0.3) if r["ticker"] not in seen and r.get("price")]
    if not new or now.timestamp() - _last_post.get(day, 0) < POST_GAP:
        return
    rec["post"] = rec.get("post", []) + [{**_cand(r), "at": t.strftime("%H:%M")} for r in new]
    _last_post[day] = now.timestamp()
    await ledger._put(f"pool/{day}.json", rec)


async def settle(now: datetime | None = None, max_days: int = 400) -> int:
    """Score every finished, unscored day. Returns how many days were settled."""
    now = now or datetime.now(timezone.utc)
    t = now.astimezone(ledger.IST)
    today = t.strftime("%Y-%m-%d")
    done_today = (t.hour, t.minute) >= (16, 15)  # Yahoo's daily bar can still move just after the 15:30 close
    paths = [p for p in await ledger._list("pool/") if ledger.is_day_file(p)][-max_days:]
    todo = []
    for p in paths:
        day = p.rsplit("/", 1)[-1].removesuffix(".json")
        if day > today or (day == today and not done_today):
            continue
        rec = await _load(day)
        if rec and not rec.get("settled"):
            todo.append(rec)
    if not todo:
        return 0
    nifty = await market.daily_ohlc("^NSEI", "1y")
    nd = sorted(nifty)
    bars: dict[str, dict] = {}
    n = 0
    for rec in todo:
        day = rec["date"]
        if day not in nifty:
            if not (day < today and nd and day < nd[-1]):
                continue  # Yahoo may still add the day's bar: try again later
            if not tradingdays.is_trading_day(day):  # a holiday after all
                rec.update(settled=True, holiday=True)
                await ledger._put(f"pool/{day}.json", rec)
                continue
            # a trading day Yahoo has no Nifty bar for (it drops days now and then): score the stocks anyway,
            # without the gap, rather than losing the day as a "holiday"
            rec["ngap"] = None
        else:
            i = nd.index(day)
            rec["ngap"] = round(nifty[day][0] / nifty[nd[i - 1]][3] - 1, 5) if i > 0 else None
        for c in rec["cands"] + rec.get("post", []):
            st = STOCK_BY_TICKER.get(c["t"])
            if not st:
                continue
            if c["t"] not in bars:
                try:
                    bars[c["t"]] = await market.daily_ohlc(st.yahoo, "1y")
                except Exception:  # noqa: BLE001
                    bars[c["t"]] = {}
            b = bars[c["t"]].get(day)
            if not b or not b[0] or not b[3]:
                continue
            c["r_oc"] = round(b[3] / b[0] - 1, 5)
            days_c = sorted(bars[c["t"]])
            j = days_c.index(day)
            if j > 0 and bars[c["t"]][days_c[j - 1]][3]:
                c["o"], c["pc"] = round(b[0], 4), round(bars[c["t"]][days_c[j - 1]][3], 4)
            if c.get("at") and c.get("ref"):
                c["r_rc"] = round(b[3] / c["ref"] - 1, 5)
        rec["settled"] = True
        await ledger._put(f"pool/{day}.json", rec)
        _mem[day] = rec
        n += 1
    return n


_limit: dict[str, tuple] = {}


def _learn_rows(days: dict[str, dict], after: str, before: str) -> list[tuple[dict, float]]:
    """Settled SELL calls with the model's inputs, for retraining: 'pre' moved on to the official open (the
    training data measured the move since the news up to the open: a short gains as the open falls)."""
    out = []
    for d in sorted(days):
        if not (after < d < before):
            continue
        for c in days[d].get("cands") or []:
            lx, r = c.get("lx"), c.get("r_oc")
            if not lx or r is None or c.get("t") in NOT_INTRADAY or not c.get("o") or not c.get("pc"):
                continue
            sig = max(float(lx.get("sig") or 0.02), 0.003)
            raw = {**lx, "pre": float(lx.get("pre") or 0.0) - math.log(c["o"] / c["pc"]) / sig}
            out.append((raw, r))
    return out


async def limit_model(now: datetime | None = None):
    """This month's SELL 1D model: the shipped sums plus every settled live call before the month (cached)."""
    from app.signals import limitlearn
    now = now or datetime.now(timezone.utc)
    month = now.astimezone(ledger.IST).strftime("%Y-%m")
    if month in _limit:
        return _limit[month]
    base = limitlearn.shipped()["trained_through"]
    rows = _learn_rows(await live_days(), base, month + "-01")
    res = limitlearn.model_from(rows)
    _limit.clear()
    _limit[month] = res
    return res


async def live_days() -> dict[str, dict]:
    days = [p.rsplit("/", 1)[-1].removesuffix(".json") for p in await ledger._list("pool/") if ledger.is_day_file(p)]
    sem = asyncio.Semaphore(16)

    async def one(day: str) -> dict | None:
        async with sem:
            return await _load(day)

    recs = await asyncio.gather(*[one(d) for d in days])
    await ledger.flush_bundle("pool/")
    return {d: r for d, r in zip(days, recs) if r and r.get("settled") and not r.get("holiday")}


async def learned(now: datetime | None = None) -> dict | None:
    """This month's SELL 1D rule, re-picked on every scored day before the month (cached per month)."""
    now = now or datetime.now(timezone.utc)
    month = now.astimezone(ledger.IST).strftime("%Y-%m")
    if month in _rule:
        return _rule[month]
    if time.time() - _rule_miss.get(month, 0) < 600:
        return None
    _rule_miss[month] = time.time()  # cleared on success; stops every request retrying a failing pick
    path = f"pool/rule-{month}.json"
    try:
        got = await ledger._get(path)
    except Exception:  # noqa: BLE001
        return None
    if not got:
        try:
            await settle(now)
            live = await live_days()
        except Exception as e:  # noqa: BLE001
            logger.warning("pool settle/load failed: %s", str(e) or type(e).__name__)
            return None
        days = {**seed().get("days", {}), **live}
        got = {**pick(days, month), "guard": guard(days, month), "month": month, "live_days": sum(1 for d in live if d < month),
               "seed_days": sum(1 for d in seed().get("days", {}) if d < month),
               "picked_at": now.astimezone(ledger.IST).strftime("%Y-%m-%d %H:%M")}
        await ledger._put(path, got)
    _rule[month] = got
    _rule_miss.pop(month, None)
    return got


# ───────────────────────── background learning (sector memory, guard) ─────────────────────────

MEM_K0 = 20          # pseudo-trades at the all-candidate mean (shrinkage)
FULL_TILT = 0.005    # a sector averaging +-0.5% a trade gets the full x2 / x0 tilt
GUARD_LOOK = 60      # trading days the monthly guard looks back
GUARD_MIN = 20       # evaluated days needed before the learner may trade
CATASTROPHE = 0.025  # within a month, learner this far behind the frozen copy (sum of daily returns) -> off
EVAL_START = "2026-03"  # first month the system is scored on (as in the walk-forward)
# Off since 12 Dec 2026: on 2022-23, 2024-25 and 2026 (scripts/bt_improve.py) the sector tilt lowered the
# average day in every period (2024-25: Rs15k -> Rs15.4k vs Rs36.3k frozen). The memory still records,
# so its table stays visible, but the plain velocity ranking trades.
LEARNER_ENABLED = False


def sector(ticker: str) -> str:
    st = STOCK_BY_TICKER.get(ticker)
    return st.sector if st else "?"


def _usable(c: dict) -> bool:
    return c.get("r_oc") is not None and c.get("t") not in NOT_INTRADAY


class Memory:
    """Shrunk running mean of after-cost short results per sector, from every candidate (traded or not)."""

    def __init__(self, k0: int = MEM_K0):
        self.k0 = k0
        self.s: dict[str, float] = {}
        self.n: dict[str, int] = {}
        self.S, self.N = 0.0, 0

    def learn(self, day: dict, floor: float = 0.3) -> None:
        for c in day.get("cands") or []:
            if _usable(c) and abs(c["net"]) >= floor and c.get("t"):
                k = sector(c["t"])
                r = -c["r_oc"] - COST
                self.s[k] = self.s.get(k, 0.0) + r
                self.n[k] = self.n.get(k, 0) + 1
                self.S += r
                self.N += 1

    def mean(self, sec: str) -> float:
        prior = self.S / self.N if self.N else 0.0
        return (self.s.get(sec, 0.0) + self.k0 * prior) / (self.n.get(sec, 0) + self.k0)

    def tilt(self, ticker: str) -> float:
        return max(-1.0, min(1.0, self.mean(sector(ticker)) / FULL_TILT))

    def table(self) -> list[dict]:
        return sorted(({"sector": k, "avg_pct": round(self.mean(k) * 100, 3), "n": self.n[k],
                        "tilt": round(max(-1.0, min(1.0, self.mean(k) / FULL_TILT)), 2)} for k in self.n),
                      key=lambda r: r["avg_pct"])


def _passes(d: dict, p: dict) -> bool:
    if p["vix"] is not None and d.get("vix_pct") is not None and d["vix_pct"] > p["vix"]:
        return False
    if p["ngap"] is not None and d.get("ngap") is not None and d["ngap"] > p["ngap"]:
        return False
    if p["trend"] is not None and d.get("nifty_tr5") is not None and d["nifty_tr5"] > p["trend"]:
        return False
    return True


def _pick_day(d: dict, p: dict, mem: Memory | None) -> list[dict]:
    """The day's shorts under rule p: plain velocity ranking (mem None) or the learner's tilted ranking.
    Hard limits: same filters and floor as the rule, shorts only, at most K_CAP."""
    if not d.get("cands") or not _passes(d, p):
        return []
    sel = [c for c in d["cands"] if _usable(c) and abs(c["net"]) >= p["min_net"]]
    if mem is None:
        key = lambda c: -(c.get("vel") or 0)  # noqa: E731
    else:
        key = lambda c: -(c.get("vel") or 0) * (1 + mem.tilt(c.get("t", "")))  # noqa: E731
    out = sorted(sel, key=key)[: min(p["k"], K_CAP)]
    assert len(out) <= K_CAP
    return out


def _avg(sel: list[dict]) -> float:
    return sum(-c["r_oc"] - COST for c in sel) / len(sel) if sel else 0.0


def replay(days: dict[str, dict], rules_by_month: dict[str, dict], only: set[str]) -> dict[str, tuple[float, float]]:
    """(frozen, learner) result of each day in `only`, with the memory learning from every earlier day."""
    mem, out = Memory(), {}
    for d in sorted(days):
        if d in only:
            p = rules_by_month[d[:7]]
            out[d] = (_avg(_pick_day(days[d], p, None)), _avg(_pick_day(days[d], p, mem)))
        mem.learn(days[d])
    return out


def guard(days: dict[str, dict], month: str, rules_by_month: dict[str, dict] | None = None) -> dict:
    """Should the learner trade `month`? Only if it beat the frozen copy over the last GUARD_LOOK evaluated days."""
    ev = [d for d in sorted(days) if EVAL_START <= d[:7] < month]
    look = ev[-GUARD_LOOK:]
    if len(ev) < GUARD_MIN:
        return {"learner_on": False, "days": len(look), "learner_pct": 0.0, "frozen_pct": 0.0,
                "why": f"needs {GUARD_MIN} scored days first"}
    rbm = dict(rules_by_month or {})
    for m in {d[:7] for d in look} - set(rbm):
        rbm[m] = pick(days, m)["rule"]
    r = replay(days, rbm, set(look))
    lp, fp = sum(v[1] for v in r.values()), sum(v[0] for v in r.values())
    return {"learner_on": lp > fp, "days": len(look), "learner_pct": round(lp * 100, 2), "frozen_pct": round(fp * 100, 2),
            "why": "learner beat the frozen copy" if lp > fp else "frozen copy did as well or better"}


_state: dict[str, dict] = {}


async def learning_state(now: datetime | None = None) -> dict | None:
    """Today's background-learning state: the sector memory (all scored days before today), whether the
    learner trades (monthly guard, catastrophe switch) and the plain-English log line. Cached per day."""
    now = now or datetime.now(timezone.utc)
    t = now.astimezone(ledger.IST)
    today, month = t.strftime("%Y-%m-%d"), t.strftime("%Y-%m")
    hit = _state.get(today)
    if hit and time.time() - hit["_at"] < 1800:
        return hit
    lr = await learned(now)
    if not lr:
        return None
    try:
        live = await live_days()
    except Exception as e:  # noqa: BLE001
        logger.warning("pool load failed: %s", str(e) or type(e).__name__)
        return None
    days = {d: v for d, v in {**seed().get("days", {}), **live}.items() if d < today}
    g = lr.get("guard")
    if g is None:  # rule files written before background learning existed
        g = guard(days, month)
        try:
            await ledger._put(f"pool/rule-{month}.json", {**lr, "guard": g})
            _rule[month] = {**lr, "guard": g}
        except Exception:  # noqa: BLE001
            pass
    mem = Memory()
    for d in sorted(days):
        mem.learn(days[d])
    on, killed, gap = bool(g.get("learner_on")) and LEARNER_ENABLED, False, 0.0
    this_month = {d for d in days if d[:7] == month}
    if on and this_month:
        r = replay(days, {month: lr["rule"]}, this_month)
        gap = sum(v[1] - v[0] for v in r.values())
        killed = gap < -CATASTROPHE
    tab = mem.table()
    big = [x for x in tab if x["n"] >= 10]
    low = ", ".join(f"{x['sector']} {x['avg_pct']:+.2f}% ({x['n']})" for x in big[:2]) or "nothing yet"
    high = ", ".join(f"{x['sector']} {x['avg_pct']:+.2f}% ({x['n']})" for x in big[::-1][:2]) or "nothing yet"
    who = "learner" if on and not killed else "frozen copy"
    text = (f"{month}: the {who} ranks the trades this month. "
            + ("" if LEARNER_ENABLED else "Sector learner is switched off (it lost to the plain ranking on 2022-25 and 2026). ")
            + (f"Learner switched off: {gap * 100:+.2f}% behind the frozen copy this month. " if killed else "")
            + f"Last {g.get('days', 0)} scored days: learner {g.get('learner_pct', 0):+.2f}%, frozen {g.get('frozen_pct', 0):+.2f}% "
            f"({g.get('why', '')}). Least trusted sectors: {low}. Most trusted: {high}.")
    out = {"_at": time.time(), "date": today, "learner_on": on and not killed, "guard": g, "killed": killed,
           "month_gap_pct": round(gap * 100, 2), "memory": tab, "log": text, "_mem": mem}
    _state.clear()
    _state[today] = out
    return out


def public_state(s: dict | None) -> dict | None:
    return {k: v for k, v in s.items() if not k.startswith("_")} if s else None


def as_rule(lr: dict) -> dict:
    """The learned grid rule in rules.json terms (SELL 1D)."""
    p = lr["rule"]
    return {"min_net": p["min_net"], "vix": p["vix"], "ngap": p["ngap"], "tr5_max": p["trend"],
            "top": min(p["k"], K_CAP)}


def _group(c: dict) -> str:
    if c.get("tradable"):
        return "traded"
    why = c.get("why") or "?"
    if why.startswith("ranked #"):
        return f"blocked: outside the top {K_CAP} by news velocity"
    return "blocked: " + why.split(" (")[0][:60]


async def summary(days: int = 120) -> dict:
    """What the pool has learned so far: taken vs blocked vs post-lock candidates, after costs."""
    global _summary
    if _summary and time.time() - _summary[0] < 120:
        return _summary[1]
    try:
        await settle()  # cheap when there is nothing to score (one listing)
    except Exception as e:  # noqa: BLE001
        logger.warning("pool settle failed: %s", str(e) or type(e).__name__)
    live = await live_days()
    groups: dict[str, list[float]] = {}
    for d in sorted(live)[-days:]:
        for c in live[d]["cands"]:
            if c.get("r_oc") is None:
                continue
            g = _group(c)
            if live[d].get("rebuilt") and g == "traded":  # FIOS started late: not the list that was locked
                g = "top picks rebuilt as at 08:45 (FIOS started late)"
            groups.setdefault(g, []).append(-c["r_oc"] - COST)
        for c in live[d].get("post", []):
            if c.get("r_rc") is not None:
                groups.setdefault("post-lock news", []).append(-c["r_rc"] - COST)
    stats = {g: {"n": len(v), "avg_pct": round(sum(v) / len(v) * 100, 3), "win": round(sum(x > 0 for x in v) / len(v), 2)}
             for g, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))}
    lr = await learned()
    day = datetime.now(ledger.IST).strftime("%Y-%m-%d")
    try:
        tr = await _load(day)
    except Exception:  # noqa: BLE001
        tr = None
    today = {"date": day, "candidates": len(tr["cands"]), "post_lock": len(tr.get("post", [])),
             "recorded_at": tr.get("recorded_at"), "rebuilt": tr.get("rebuilt")} if tr else None
    # the newest scored day, stock by stock, so a blocked winner (or loser) can be named
    scored = [d for d in sorted(live) if any(c.get("r_oc") is not None for c in live[d]["cands"])]
    latest = None
    if scored:
        d = scored[-1]
        row = lambda c, r: {"t": c["t"], "net": c.get("net"), "vel": c.get("vel"), "at": c.get("at"),  # noqa: E731
                            "pct": round((-r - COST) * 100, 3)}
        latest = {"date": d,
                  "cands": [{**row(c, c["r_oc"]), "group": _group(c), "why": c.get("why")}
                            for c in live[d]["cands"] if c.get("r_oc") is not None],
                  "post": [row(c, c["r_rc"]) for c in live[d].get("post", []) if c.get("r_rc") is not None]}
    try:
        bg = public_state(await learning_state())
    except Exception as e:  # noqa: BLE001
        logger.warning("learning state failed: %s", str(e) or type(e).__name__)
        bg = None
    out = {"live_days": len(live), "today": today, "latest": latest, "background": bg, "seed_days": len(seed().get("days", {})), "groups": stats, "rule": lr,
           "how": "Every SELL call FIOS makes is scored at the close, traded or not. On the first visit "
                  "of each month the SELL rule is re-picked on all scored days before that month."}
    _summary = (time.time(), out)
    return out
