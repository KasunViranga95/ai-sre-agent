"""Incident history in SQLite."""
from __future__ import annotations

import json
import sqlite3
import threading
import time

from .diagnose import Diagnosis

QUIET = ("healthy", "planned_stop", "starting")
CONFIRM_ROUNDS = 2      # ignore a single failed check
NOT_FIXED_AFTER = 600   # a workaround that has not helped by then did not work


class Store:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""create table if not exists incidents(
            id integer primary key, key text, opened real, resolved real, rule text, ai text)""")
        have = [c["name"] for c in self.db.execute("pragma table_info(incidents)")]
        for column in ("facts", "evidence", "sn"):
            if column not in have:
                self.db.execute(f"alter table incidents add column {column} text")
        self.db.execute("create table if not exists settings(name text primary key, value text)")
        self.db.execute("""create table if not exists events(
            incident integer, time real, kind text, text text, public text)""")
        self.seen: dict[str, int] = {}
        self.gone: dict[int, int] = {}

    def _event(self, incident, kind, text, public=None, now=None):
        self.db.execute("insert into events values(?,?,?,?,?)", (incident, now or time.time(), kind, text, public or text))

    def event(self, incident, kind, text, public=None):
        """public is the wording for the public site, when text holds a detail that should stay private."""
        with self.lock, self.db:
            self._event(incident, kind, text, public)

    def update(self, found: list[Diagnosis], now=None, facts: str | None = None) -> list[tuple[int, Diagnosis]]:
        """Open and close incidents. Returns the ones opened now."""
        now = now or time.time()
        current = {f"{d.kind}:{d.env or ''}": d for d in found if d.kind not in QUIET}
        blind = any(d.kind in ("cannot_tell", "starting") for d in found)
        planned = any(d.kind == "planned_stop" for d in found)
        opened = []
        with self.lock, self.db:
            active = {r["key"]: r["id"] for r in self.db.execute("select id,key from incidents where resolved is null and key not like 'manual:%'")}
            self.seen = {k: self.seen.get(k, 0) + 1 for k in current}
            for key, d in current.items():
                if key in active:
                    self.gone.pop(active[key], None)
                    self._check_workaround(active[key], now)
                elif self.seen[key] >= CONFIRM_ROUNDS:
                    cur = self.db.execute("insert into incidents(key,opened,rule,facts) values(?,?,?,?)",
                                          (key, now, d.model_dump_json(), facts))
                    self._event(cur.lastrowid, "opened", f"Problem confirmed by two checks: {d.title}", now=now)
                    opened.append((cur.lastrowid, d))
            for key, i in active.items():
                if key in current or blind:         # without a clear answer, an incident is not over
                    continue
                self.gone[i] = self.gone.get(i, 0) + 1
                if self.gone[i] >= CONFIRM_ROUNDS:
                    self.db.execute("update incidents set resolved=? where id=?", (now, i))
                    self._event(i, "resolved", "Closed: maintenance was turned on" if planned else "Two checks confirmed recovery", now=now)
                    self.gone.pop(i)
        return opened

    def create(self, d: Diagnosis, manual: dict, by: str) -> int:
        """An incident that a person reports. Only a person closes it, because monitoring cannot see it."""
        with self.lock, self.db:
            now = time.time()
            cur = self.db.execute("insert into incidents(key,opened,rule,facts) values('',?,?,?)", (now, d.model_dump_json(), json.dumps({"manual": manual})))
            self.db.execute("update incidents set key=? where id=?", (f"manual:{cur.lastrowid}", cur.lastrowid))
            self._event(cur.lastrowid, "opened", f"{by} created this incident", now=now)
            return cur.lastrowid

    def acknowledge(self, incident_id: int, by: str) -> bool:
        """Record that a person has seen an alert. False when it is over or was already acknowledged."""
        with self.lock, self.db:
            row = self.db.execute("select 1 from incidents where id=? and resolved is null and key not like 'manual:%' and not exists "
                                  "(select 1 from events where incident=? and kind='acknowledged')", (incident_id, incident_id)).fetchone()
            if row:
                self._event(incident_id, "acknowledged", f"{by} acknowledged the alert", "An operator acknowledged the alert")
            return bool(row)

    def resolve(self, incident_id: int, cause: str, fix: str, by: str) -> bool:
        """Close an incident that a person created."""
        with self.lock, self.db:
            row = self.db.execute("select facts from incidents where id=? and resolved is null and key like 'manual:%'", (incident_id,)).fetchone()
            if row:
                facts, now = json.loads(row["facts"]), time.time()
                facts["manual"] |= {"cause": cause, "fix": fix}
                self.db.execute("update incidents set resolved=?, facts=? where id=?", (now, json.dumps(facts), incident_id))
                self._event(incident_id, "resolved", f"{by} resolved this incident", now=now)
            return bool(row)

    def _check_workaround(self, i, now):
        last = self.db.execute("select kind,time from events where incident=? order by time desc, rowid desc limit 1", (i,)).fetchone()
        if last and last["kind"] == "done" and now - last["time"] > NOT_FIXED_AFTER:
            self._event(i, "not_fixed", "The workaround did not solve it within 10 minutes", now=now)

    def add_evidence(self, incident_id: int, evidence: list[dict]):
        with self.lock, self.db:
            self.db.execute("update incidents set evidence=? where id=?", (json.dumps(evidence), incident_id))

    def save_sync(self, incident_id: int, state: dict):
        with self.lock, self.db:
            self.db.execute("update incidents set sn=? where id=?", (json.dumps(state), incident_id))

    def to_sync(self) -> list[dict]:
        """Incidents that ServiceNow does not have in full. Those closed before the link was first set up stay out."""
        with self.lock, self.db:
            self.db.execute("insert or ignore into settings values('sync_since',?)", (str(time.time()),))
            since = float(self.db.execute("select value from settings where name='sync_since'").fetchone()[0])
            rows = self.db.execute("select * from incidents where resolved is null or resolved>=? order by id", (since,)).fetchall()
            return [i for i in map(self._load, rows) if not i["sn"].get("done")]

    def add_ai(self, incident_id: int, d: Diagnosis):
        with self.lock, self.db:
            self.db.execute("update incidents set ai=? where id=?", (d.model_dump_json(), incident_id))
            self._event(incident_id, "analysed", "Claude added its analysis")

    def _load(self, r) -> dict:
        events = self.db.execute("select time,kind,text,public from events where incident=? order by time, rowid", (r["id"],)).fetchall()
        same = self.db.execute("select min(id) first, sum(opened>? and opened<=?) recent from incidents where key=?",
                               (r["opened"] - 30 * 86400, r["opened"], r["key"])).fetchone()
        return {"problem_id": same["first"], "occurrences": same["recent"], "evidence": json.loads(r["evidence"] or "[]"),
                "sn": json.loads(r["sn"] or "{}"),
                "id": r["id"], "opened": r["opened"], "resolved": r["resolved"],
                "rule": Diagnosis.model_validate_json(r["rule"]).model_dump(),
                "ai": Diagnosis.model_validate_json(r["ai"]).model_dump() if r["ai"] else None,
                "facts": json.loads(r["facts"]) if r["facts"] else None, "events": [dict(e) for e in events]}

    def latest(self, n=30) -> list[dict]:
        with self.lock:
            return [self._load(r) for r in self.db.execute("select * from incidents order by opened desc, id desc limit ?", (n,)).fetchall()]

    def get(self, incident_id: int) -> dict | None:
        with self.lock:
            r = self.db.execute("select * from incidents where id=?", (incident_id,)).fetchone()
            return self._load(r) if r else None
