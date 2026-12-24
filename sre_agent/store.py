"""Incident history in SQLite."""
from __future__ import annotations

import sqlite3
import threading
import time

from .diagnose import Diagnosis

QUIET = ("healthy", "planned_stop", "starting")
CONFIRM_ROUNDS = 2      # ignore a single failed check


class Store:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""create table if not exists incidents(
            id integer primary key, key text, opened real, resolved real, rule text, ai text)""")
        self.seen: dict[str, int] = {}
        self.gone: dict[int, int] = {}

    def update(self, found: list[Diagnosis], now=None) -> list[tuple[int, Diagnosis]]:
        """Open and close incidents. Returns the ones opened now."""
        now = now or time.time()
        current = {f"{d.kind}:{d.env or ''}": d for d in found if d.kind not in QUIET}
        blind = any(d.kind in ("cannot_tell", "starting") for d in found)
        opened = []
        with self.lock, self.db:
            active = {r["key"]: r["id"] for r in self.db.execute("select id,key from incidents where resolved is null")}
            self.seen = {k: self.seen.get(k, 0) + 1 for k in current}
            for key, d in current.items():
                if key in active:
                    self.gone.pop(active[key], None)
                elif self.seen[key] >= CONFIRM_ROUNDS:
                    cur = self.db.execute("insert into incidents(key,opened,rule) values(?,?,?)", (key, now, d.model_dump_json()))
                    opened.append((cur.lastrowid, d))
            for key, i in active.items():
                if key in current or blind:         # without a clear answer, an incident is not over
                    continue
                self.gone[i] = self.gone.get(i, 0) + 1
                if self.gone[i] >= CONFIRM_ROUNDS:
                    self.db.execute("update incidents set resolved=? where id=?", (now, i))
                    self.gone.pop(i)
        return opened

    def add_ai(self, incident_id: int, d: Diagnosis):
        with self.lock, self.db:
            self.db.execute("update incidents set ai=? where id=?", (d.model_dump_json(), incident_id))

    def latest(self, n=30) -> list[dict]:
        with self.lock:
            rows = self.db.execute("select * from incidents order by opened desc, id desc limit ?", (n,)).fetchall()
        return [{"id": r["id"], "opened": r["opened"], "resolved": r["resolved"],
                 "rule": Diagnosis.model_validate_json(r["rule"]).model_dump(),
                 "ai": Diagnosis.model_validate_json(r["ai"]).model_dump() if r["ai"] else None} for r in rows]
