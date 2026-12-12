"""SQLite: raw events, event cursor, the action ledger and cached LLM answers.

The ledger is written BEFORE each POST and updated after it, so a crash or restart
never sends the same reply twice, and every action can be explained afterwards.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path, isolation_level=None)   # autocommit
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS events (event_id INTEGER PRIMARY KEY, body TEXT);
            CREATE TABLE IF NOT EXISTS ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, kind TEXT, params TEXT, reason TEXT,
                hotel_time REAL, status TEXT, response TEXT, created REAL);
            CREATE INDEX IF NOT EXISTS ledger_key ON ledger(key);
            CREATE TABLE IF NOT EXISTS llm_cache (k TEXT PRIMARY KEY, v TEXT);
        """)

    # -- key/value --------------------------------------------------------
    def get(self, k: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k: str, v: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, json.dumps(v)))

    # -- events -----------------------------------------------------------
    def add_event(self, event_id: int, body: dict) -> bool:
        cur = self.db.execute("INSERT OR IGNORE INTO events VALUES (?,?)", (event_id, json.dumps(body)))
        return cur.rowcount == 1

    def all_events(self) -> list[dict]:
        return [json.loads(r[0]) for r in self.db.execute("SELECT body FROM events ORDER BY event_id")]

    # -- ledger -------------------------------------------------------------
    def ledger_start(self, key: str, kind: str, params: dict, reason: str, hotel_time: float) -> int:
        cur = self.db.execute(
            "INSERT INTO ledger (key, kind, params, reason, hotel_time, status, created) VALUES (?,?,?,?,?,?,?)",
            (key, kind, json.dumps(params, default=str), reason, hotel_time, "pending", time.time()))
        return cur.lastrowid

    def ledger_finish(self, row_id: int, status: str, response: Any) -> None:
        self.db.execute("UPDATE ledger SET status=?, response=? WHERE id=?",
                        (status, json.dumps(response, default=str)[:4000], row_id))

    def ledger_has(self, key: str, statuses=("ok", "pending", "uncertain")) -> bool:
        q = f"SELECT 1 FROM ledger WHERE key=? AND status IN ({','.join('?' * len(statuses))}) LIMIT 1"
        return self.db.execute(q, (key, *statuses)).fetchone() is not None

    def ledger_rows(self, kinds: tuple[str, ...] | None = None) -> list[dict]:
        rows = self.db.execute("SELECT id, key, kind, params, reason, hotel_time, status FROM ledger ORDER BY id")
        out = []
        for r in rows:
            if kinds and r[2] not in kinds:
                continue
            out.append({"id": r[0], "key": r[1], "kind": r[2], "params": json.loads(r[3]), "reason": r[4],
                        "hotel_time": r[5], "status": r[6]})
        return out

    # -- LLM cache ------------------------------------------------------------
    def cache_get(self, k: str) -> Any:
        row = self.db.execute("SELECT v FROM llm_cache WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else None

    def cache_put(self, k: str, v: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO llm_cache VALUES (?,?)", (k, json.dumps(v, default=str)))
