"""SQLite persistence for the signal engine (zero-config; survives restarts)."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.signals.sources import Item

_DEFAULT = Path(__file__).resolve().parents[2] / "data" / "signals.db"


class Store:
    def __init__(self, path: str | None = None):
        self.path = path or os.getenv("SIGNALS_DB_PATH") or str(_DEFAULT)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL") if self.path != ":memory:" else None
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY, source TEXT, title TEXT, url TEXT, published TEXT,
                domain TEXT, publisher TEXT, text TEXT, lat REAL, lng REAL, country TEXT,
                tone REAL, themes TEXT, mentions INTEGER, credibility REAL, india INTEGER,
                extra TEXT, stored_at TEXT
            );
            CREATE INDEX IF NOT EXISTS ix_items_pub ON items(published);
            CREATE TABLE IF NOT EXISTS conflicts (id TEXT PRIMARY KEY, ts TEXT, data TEXT);
            CREATE INDEX IF NOT EXISTS ix_conf_ts ON conflicts(ts);
            CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT, updated TEXT);
        """)
        self._db.commit()

    # items ------------------------------------------------------------
    def add_items(self, items: list[Item]) -> int:
        now = datetime.now(timezone.utc).isoformat()
        rows = [(
            it.id, it.source, it.title, it.url, it.published.isoformat(), it.domain, it.publisher, it.text,
            it.lat, it.lng, it.country, it.tone, json.dumps(it.themes[:40]), it.mentions, it.credibility,
            int(it.india), json.dumps(it.extra), now,
        ) for it in items]
        with self._lock:
            cur = self._db.executemany("INSERT OR IGNORE INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self._db.commit()
            return cur.rowcount

    def recent_items(self, hours: float = 36) -> list[Item]:
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._lock:
            rows = self._db.execute("SELECT * FROM items WHERE published >= ? ORDER BY published DESC", (since,)).fetchall()
        out = []
        for r in rows:
            out.append(Item(
                source=r[1], title=r[2], url=r[3], published=datetime.fromisoformat(r[4]), domain=r[5] or "",
                publisher=r[6] or "", text=r[7] or "", lat=r[8], lng=r[9], country=r[10] or "", tone=r[11],
                themes=json.loads(r[12] or "[]"), mentions=r[13] or 1, credibility=r[14] or 0.5,
                india=bool(r[15]), extra=json.loads(r[16] or "{}"),
            ))
        return out

    # conflict layer -----------------------------------------------------
    def add_conflicts(self, events: list[dict]) -> None:
        rows = [(e["id"], e.get("ts", ""), json.dumps(e)) for e in events]
        with self._lock:
            self._db.executemany("INSERT OR IGNORE INTO conflicts VALUES (?,?,?)", rows)
            self._db.commit()

    def recent_conflicts(self, hours: float = 24, limit: int = 600) -> list[dict]:
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y%m%d%H%M%S")
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM conflicts WHERE ts >= ? ORDER BY ts DESC LIMIT ?", (since, limit * 3)
            ).fetchall()
        evs = [json.loads(r[0]) for r in rows]
        evs.sort(key=lambda e: e.get("mentions", 0), reverse=True)
        return evs[:limit]

    # kv ---------------------------------------------------------------
    def get(self, k: str, default=None):
        with self._lock:
            r = self._db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def set(self, k: str, v) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO kv VALUES (?,?,?)",
                             (k, json.dumps(v), datetime.now(timezone.utc).isoformat()))
            self._db.commit()

    def prune(self, days: float = 7) -> None:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cts = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y%m%d%H%M%S")
        with self._lock:
            self._db.execute("DELETE FROM items WHERE published < ?", (since,))
            self._db.execute("DELETE FROM conflicts WHERE ts < ?", (cts,))
            self._db.commit()
