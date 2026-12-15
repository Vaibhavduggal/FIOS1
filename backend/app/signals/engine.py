"""
Signal engine: news items -> driver hits -> events -> stock & index signals.

Everything here is deterministic and explainable:
  detect()          which drivers / companies an item mentions, and in which direction
  build_events()    cluster hits by (driver, direction) into live events, scored by
                    source quality, corroboration, recency and direction clarity
  expand_signals()  walk the driver map (incl. second-order chains) to stocks/indices,
                    adjusted by each stock's measured sensitivity (beta) when available
  stock_board()     net bullish/bearish view per stock across all live events
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.signals.drivers import COMPANY_NEGATIVE, COMPANY_POSITIVE, DOWN_WORDS, DRIVER_BY_ID, DRIVERS, UP_WORDS
from app.signals.sources import Item
from app.signals.universe import INDEX_BY_SYMBOL, INDICES, MACRO, STOCK_BY_TICKER, STOCKS, Stock, stocks_with_tag

INDIA_CTX = re.compile(
    r"\b(india\w*|sensex|nifty|nse|bse|rupee|crore|lakh|rbi|sebi|modi|delhi|mumbai|dalal street|"
    r"new delhi|centre's|union budget|gst)\b|₹|\brs\.? ?\d",
    re.I,
)

HALF_LIFE_H = 4.0  # recency decay for an item's contribution
EVENT_WINDOW_H = 24.0  # items older than this don't feed live events


@dataclass
class Hit:
    driver: str  # driver id or "company:<TICKER>"
    direction: int  # +1 / -1
    strength: float  # 0..1 match quality
    clarity: float  # 0..1 how unambiguous the direction is
    evidence: str  # matched snippet


# ───────────────────────── detection ─────────────────────────

def _alias_patterns() -> list[tuple[Stock, re.Pattern, bool]]:
    """(stock, pattern, needs_india_context). Short all-caps and ambiguous aliases need context."""
    pats = []
    for s in STOCKS:
        for a in s.aliases:
            a_clean = a.strip()
            cs = a_clean.isupper() and len(a_clean) <= 5
            flags = 0 if cs else re.I
            pats.append((s, re.compile(r"(?<![\w&])" + re.escape(a_clean) + r"(?![\w&])", flags), cs))
        for a in s.ambiguous:
            pats.append((s, re.compile(r"(?<![\w&])" + re.escape(a) + r"(?![\w&])"), True))
    return pats


_ALIASES = _alias_patterns()


def india_context(item: Item) -> bool:
    return item.india or item.country == "IN" or item.source == "x" or bool(INDIA_CTX.search(item.full_text))


def _window(text: str, m: re.Match, pad: int = 80) -> str:
    return text[max(0, m.start() - pad): m.end() + pad]


def detect_drivers(item: Item) -> list[Hit]:
    text = item.full_text
    ictx = india_context(item)
    hits: list[Hit] = []
    themes = set(item.themes)
    for d in DRIVERS:
        if d.india_context and not ictx:
            continue
        matches = [(m, implied) for pat, implied in d.compiled() if (m := pat.search(text))]
        if not matches:
            continue
        implied_sum = sum(i for _, i in matches)
        if implied_sum:
            direction = 1 if implied_sum > 0 else -1
            clarity = 1.0 if all(i * direction >= 0 for _, i in matches) else 0.6  # i may be weighted (e.g. -5)
        elif any(i for _, i in matches):  # conflicting implied directions cancel out
            continue
        elif d.event_like:
            direction, clarity = 1, 0.8
        else:
            up = down = 0
            for m, _ in matches:
                w = _window(text, m)
                up += len(UP_WORDS.findall(w))
                down += len(DOWN_WORDS.findall(w))
            if up == down:
                continue  # e.g. "oil prices steady" -> no directional signal
            direction = 1 if up > down else -1
            clarity = abs(up - down) / (up + down)
        strength = min(1.0, 0.55 + 0.15 * (len(matches) - 1))
        if themes and themes.intersection(d.gdelt_themes):
            strength = min(1.0, strength + 0.15)
        snippet = _window(text, matches[0][0], 60).strip()
        hits.append(Hit(d.id, direction, strength, clarity, snippet))
    return hits


def detect_companies(item: Item) -> list[Hit]:
    text = item.full_text
    ictx = india_context(item)
    found: dict[str, Stock] = {}
    for stock, pat, needs_ctx in _ALIASES:
        if stock.ticker in found or (needs_ctx and not ictx):
            continue
        if pat.search(text):
            found[stock.ticker] = stock
    if not found or len(found) > 4:  # listicles / market wraps mention many names: skip
        return []
    pos = len(COMPANY_POSITIVE.findall(text))
    neg = len(COMPANY_NEGATIVE.findall(text))
    if pos == neg:
        return []
    direction = 1 if pos > neg else -1
    clarity = abs(pos - neg) / (pos + neg)
    return [Hit(f"company:{t}", direction, 0.7, clarity, text[:200]) for t in found]


def detect(item: Item) -> list[Hit]:
    explicit = (item.extra or {}).get("hits")
    if explicit:  # physical / satellite findings carry their own driver hits
        return [Hit(d, s, float(st), 1.0, item.title[:200]) for d, s, st in explicit
                if d in DRIVER_BY_ID or (d.startswith("company:") and d.split(":", 1)[1] in STOCK_BY_TICKER)]
    return detect_drivers(item) + detect_companies(item)


# ───────────────────────── events ─────────────────────────

@dataclass
class Event:
    id: str
    driver: str
    direction: int
    title: str
    label: str
    category: str
    items: list[dict] = field(default_factory=list)
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    intensity: float = 0.0
    confidence: float = 0.0
    confidence_parts: dict = field(default_factory=dict)
    sources: int = 0
    lat: float | None = None
    lng: float | None = None
    country: str = ""
    tone: float | None = None
    signals: list[dict] = field(default_factory=list)
    indices: list[dict] = field(default_factory=list)
    chain: list[str] = field(default_factory=list)
    velocity: float = 0.0  # share of the event's stories published in the last 3h (World Monitor "velocity")

    def to_dict(self) -> dict:
        return {
            "id": self.id, "driver": self.driver, "direction": self.direction, "title": self.title,
            "label": self.label, "category": self.category,
            "first_seen": self.first_seen.isoformat() if self.first_seen else None,
            "last_seen": self.last_seen.isoformat() if self.last_seen else None,
            "intensity": round(self.intensity, 3), "confidence": round(self.confidence, 3),
            "confidence_parts": self.confidence_parts, "sources": self.sources,
            "n_items": len(self.items), "lat": self.lat, "lng": self.lng, "country": self.country,
            "tone": self.tone, "signals": self.signals, "indices": self.indices,
            "items": self.items[:12], "chain": self.chain, "velocity": round(self.velocity, 3),
        }


def _age_h(ts: datetime, now: datetime) -> float:
    return max(0.0, (now - ts).total_seconds() / 3600)


def build_events(items: list[Item], now: datetime | None = None, weigh=None,
                 half_life_h: float | None = None) -> list[Event]:
    """weigh(item, hit) -> multiplier (e.g. from Jev); 0 drops the hit."""
    now = now or datetime.now(timezone.utc)
    hl = half_life_h or HALF_LIFE_H
    groups: dict[tuple[str, int], list[tuple[Item, Hit]]] = defaultdict(list)
    for it in items:
        if _age_h(it.published, now) > EVENT_WINDOW_H:
            continue
        for h in detect(it):
            if weigh is not None:
                w = weigh(it, h)  # negative = the reader is confident the direction is reversed
                if abs(w) <= 0.05:
                    continue
                if w != 1.0:
                    d = -h.direction if w < 0 else h.direction
                    h = Hit(h.driver, d, min(1.0, h.strength * abs(w)), h.clarity, h.evidence)
            groups[(h.driver, h.direction)].append((it, h))

    events: list[Event] = []
    for (driver_id, direction), pairs in groups.items():
        # dedupe identical headlines (syndication) but count their publishers as corroboration
        seen_titles: dict[str, tuple[Item, Hit]] = {}
        publishers = set()
        for it, h in pairs:
            publishers.add((it.publisher or it.domain or it.source).lower())
            key = re.sub(r"\W+", " ", it.title.lower()).strip()[:90]
            prev = seen_titles.get(key)
            if prev is None or it.credibility > prev[0].credibility:
                seen_titles[key] = (it, h)
        uniq = list(seen_titles.values())

        mass = 0.0
        for it, h in uniq:
            rec = 0.5 ** (_age_h(it.published, now) / hl)
            mass += h.strength * it.credibility * rec * (1 + 0.15 * math.log1p(it.mentions - 1))
        intensity = 1 - math.exp(-mass / 1.5)

        max_cred = max(it.credibility for it, _ in uniq)
        corroboration = min(1.0, len(publishers) / 4)
        clarity = sum(h.clarity for _, h in uniq) / len(uniq)
        match_q = sum(h.strength for _, h in uniq) / len(uniq)
        confidence = 0.35 * max_cred + 0.25 * corroboration + 0.2 * clarity + 0.2 * match_q
        parts = {
            "source_quality": round(max_cred, 2), "corroboration": round(corroboration, 2),
            "direction_clarity": round(clarity, 2), "match_quality": round(match_q, 2),
            "publishers": len(publishers),
        }

        uniq.sort(key=lambda p: (p[0].credibility * p[1].strength, p[0].published), reverse=True)
        lead = uniq[0][0]
        geo = Counter((round(it.lat, 1), round(it.lng, 1), it.country) for it, _ in uniq if it.lat is not None)
        lat = lng = None
        country = ""
        if geo:
            (lat, lng, country), _ = geo.most_common(1)[0]
        tones = [it.tone for it, _ in uniq if it.tone is not None]

        if driver_id.startswith("company:"):
            t = driver_id.split(":", 1)[1]
            st = STOCK_BY_TICKER[t]
            label = f"{st.name}: {'positive' if direction > 0 else 'negative'} news"
            category = "company"
            name = st.name
        else:
            d = DRIVER_BY_ID[driver_id]
            label = f"{d.name}: {d.up_label if direction > 0 else d.down_label}"
            category = d.category
            name = d.name
        ev_id = hashlib.sha1(f"{driver_id}|{direction}".encode()).hexdigest()[:12]
        events.append(Event(
            id=ev_id, driver=driver_id, direction=direction, title=lead.title, label=label or name,
            category=category,
            items=[{
                "title": it.title, "url": it.url, "publisher": it.publisher or it.domain, "source": it.source,
                "published": it.published.isoformat(), "credibility": it.credibility, "evidence": h.evidence,
            } for it, h in sorted(uniq, key=lambda p: p[0].published, reverse=True)],
            first_seen=min(it.published for it, _ in pairs), last_seen=max(it.published for it, _ in pairs),
            intensity=intensity, confidence=confidence, confidence_parts=parts, sources=len(publishers),
            lat=lat, lng=lng, country=country, tone=round(sum(tones) / len(tones), 2) if tones else None,
            velocity=sum(1 for it, _ in uniq if _age_h(it.published, now) <= 3) / max(1, len(uniq)),
        ))
    events.sort(key=lambda e: e.intensity * e.confidence, reverse=True)
    return events


# ───────────────────────── signals ─────────────────────────

def _targets(target: str) -> tuple[list[Stock], list[str]]:
    kind, val = target.split(":", 1)
    if kind == "tag":
        return stocks_with_tag(val), []
    if kind == "stock":
        return ([STOCK_BY_TICKER[val]] if val in STOCK_BY_TICKER else []), []
    if kind == "index":
        return [], [val]
    return [], []


def expand_signals(ev: Event, betas: dict | None = None, macro_quotes: dict | None = None) -> None:
    """Fill ev.signals / ev.indices / ev.chain from the driver map (incl. 2-level chains)."""
    betas = betas or {}
    macro_quotes = macro_quotes or {}
    stock_sig: dict[str, dict] = {}
    index_sig: dict[str, dict] = {}

    if ev.driver.startswith("company:"):
        t = ev.driver.split(":", 1)[1]
        st = STOCK_BY_TICKER[t]
        stock_sig[t] = _sig(st, ev.direction, ev.intensity * 0.9, [ev.title], "direct", None, ev, betas, macro_quotes)
        ev.signals = list(stock_sig.values())
        ev.chain = [ev.title, f"{st.name} ({t}) {'↑' if ev.direction > 0 else '↓'}"]
        return

    # walk driver -> chains (depth 2)
    frontier = [(ev.driver, ev.direction, 1.0, [])]
    visited = set()
    chain_desc = []
    depth = 0
    while frontier and depth < 3:
        nxt = []
        for drv_id, dirn, factor, path in frontier:
            if drv_id in visited:
                continue
            visited.add(drv_id)
            d = DRIVER_BY_ID[drv_id]
            step = f"{d.name} {'↑' if dirn > 0 else '↓'}" if not d.event_like else (d.up_label if dirn > 0 else d.down_label) or d.name
            new_path = path + [step]
            if depth > 0:
                chain_desc.append(" → ".join(new_path))
            for imp in d.impacts:
                stocks, idxs = _targets(imp.target)
                s_dir = imp.sign * dirn
                score = ev.intensity * imp.weight * factor
                for st in stocks:
                    cand = _sig(st, s_dir, score, new_path + [imp.why], "direct" if depth == 0 else "indirect",
                                d, ev, betas, macro_quotes, imp_sign=imp.sign, drv_dir=dirn)
                    cur = stock_sig.get(st.ticker)
                    if cur is None or cand["score"] > cur["score"]:
                        stock_sig[st.ticker] = cand
                for ix in idxs:
                    cur = index_sig.get(ix)
                    if cur is None or score > cur["score"]:
                        index_sig[ix] = {"symbol": ix, "name": INDEX_BY_SYMBOL[ix].name, "direction": s_dir,
                                         "score": round(score, 3), "why": imp.why, "path": new_path}
            for ch_id, ch_sign, ch_w in d.chains:
                nxt.append((ch_id, dirn * ch_sign, factor * ch_w, new_path))
        frontier = nxt
        depth += 1

    # roll stock signals up into sector indices
    for ix in INDICES:
        if not ix.tags or ix.symbol in index_sig:
            continue
        members = [s for s in stock_sig.values() if set(STOCK_BY_TICKER[s["ticker"]].tags) & set(ix.tags)]
        if len(members) >= 2:
            net = sum(m["direction"] * m["score"] for m in members) / len(members)
            if abs(net) > 0.02:
                index_sig[ix.symbol] = {"symbol": ix.symbol, "name": ix.name, "direction": 1 if net > 0 else -1,
                                        "score": round(abs(net), 3), "why": f"Roll-up of {len(members)} constituents",
                                        "path": []}

    ev.signals = sorted(stock_sig.values(), key=lambda s: s["score"], reverse=True)
    ev.indices = sorted(index_sig.values(), key=lambda s: s["score"], reverse=True)
    root = DRIVER_BY_ID[ev.driver]
    ev.chain = [ev.title, root.up_label if ev.direction > 0 else root.down_label] + chain_desc


def _sig(st: Stock, direction: int, score: float, path: list[str], kind: str, d, ev: Event,
         betas: dict, macro_quotes: dict, imp_sign: int = 0, drv_dir: int = 0) -> dict:
    conf = ev.confidence * (1.0 if kind == "direct" else 0.85)
    sig = {
        "ticker": st.ticker, "name": st.name, "sector": st.sector, "direction": direction,
        "score": round(score, 3), "kind": kind, "path": path, "why": path[-1] if path else "",
        "confidence": None, "beta": None, "implied_move_pct": None, "flags": [],
    }
    if d is not None and d.proxy:
        proxy_sym = MACRO[d.proxy][0]
        b = betas.get(f"{st.yahoo}|{proxy_sym}")
        if b and b.get("n"):  # n=0 marks a failed computation (no price history)
            sig["beta"] = {**b, "proxy": d.proxy, "proxy_label": MACRO[d.proxy][1]}
            significant = abs(b.get("t", 0)) >= 2
            hist_sign = (1 if b["beta"] > 0 else -1) * d.proxy_sign
            if significant and hist_sign == imp_sign:
                conf = min(1.0, conf + 0.1)
            elif significant and hist_sign != imp_sign:
                conf = max(0.0, conf - 0.2)
                sig["flags"].append("history_disagrees")
            q = macro_quotes.get(d.proxy)
            if q and q.get("change_pct") is not None and significant:
                obs = q["change_pct"]
                # use today's real proxy move only if it agrees with the event direction
                if (obs > 0) == (drv_dir * d.proxy_sign > 0) and abs(obs) >= 0.3:
                    sig["implied_move_pct"] = round(b["beta"] * obs, 2)
                    sig["implied_basis"] = f"{MACRO[d.proxy][1]} {obs:+.2f}% today × beta {b['beta']:+.2f}"
    sig["confidence"] = round(conf, 3)
    return sig


def stock_board(events: list[Event], limit: int = 60) -> list[dict]:
    """Net view per stock across all live events."""
    agg: dict[str, dict] = {}
    for ev in events:
        for s in ev.signals:
            a = agg.setdefault(s["ticker"], {
                "ticker": s["ticker"], "name": s["name"], "sector": s["sector"], "net": 0.0,
                "bull": 0.0, "bear": 0.0, "events": [], "implied_move_pct": None, "confidence": 0.0,
            })
            v = s["direction"] * s["score"]
            a["net"] += v
            a["bull" if v > 0 else "bear"] += abs(v)
            a["confidence"] = max(a["confidence"], s["confidence"] or 0)
            a["events"].append({"event_id": ev.id, "label": ev.label, "direction": s["direction"],
                                "score": s["score"], "why": s["why"], "kind": s["kind"]})
            if s.get("implied_move_pct") is not None:
                a["implied_move_pct"] = round((a["implied_move_pct"] or 0) + s["implied_move_pct"], 2)
    out = []
    for a in agg.values():
        a["net"] = round(a["net"], 3)
        a["bull"] = round(a["bull"], 3)
        a["bear"] = round(a["bear"], 3)
        a["bias"] = "bullish" if a["net"] > 0.02 else "bearish" if a["net"] < -0.02 else "mixed"
        a["conflicted"] = min(a["bull"], a["bear"]) > 0.35 * max(a["bull"], a["bear"]) and min(a["bull"], a["bear"]) > 0.05
        a["events"].sort(key=lambda e: e["score"], reverse=True)
        out.append(a)
    out.sort(key=lambda a: abs(a["net"]), reverse=True)
    return out[:limit]


def simulate(driver_id: str, move: float, betas: dict) -> dict:
    """What-if: driver moves by `move` (% for proxy drivers, +1/-1 for event drivers)."""
    d = DRIVER_BY_ID[driver_id]
    direction = 1 if move > 0 else -1
    fake = Event(id="sim", driver=driver_id, direction=direction, title=f"Simulated: {d.name} {move:+g}",
                 label="", category=d.category, intensity=1.0, confidence=1.0)
    proxy_q = {d.proxy: {"change_pct": move}} if d.proxy else {}
    expand_signals(fake, betas, proxy_q)
    rows = []
    for s in fake.signals:
        rows.append({k: s[k] for k in ("ticker", "name", "sector", "direction", "score", "why", "kind",
                                       "beta", "implied_move_pct", "flags")})
    return {"driver": driver_id, "name": d.name, "move": move, "proxy": d.proxy,
            "signals": rows, "indices": fake.indices, "chain": fake.chain}
