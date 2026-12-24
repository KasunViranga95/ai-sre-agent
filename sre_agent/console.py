"""Private console and watch loop. Listens on the VPN address only."""
from __future__ import annotations

import json
import logging
import os
import pathlib
import re
import socket
import threading
import time
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints

from . import policy, report, tickets
from .diagnose import Claude, Diagnosis, by_rules
from .facts import Facts, collect, trends
from .servicenow import ServiceNow
from .store import Store
from .web import check_password, make_app, pdf_response

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("sre-agent")
DATA = pathlib.Path(os.environ.get("DATA_DIR", "/data"))
RUNNER = os.environ.get("RUNNER_SOCKET", "/run/sre-runner/runner.sock")
USERS = pathlib.Path(os.environ.get("USERS_FILE", "/config/users.json"))
EVERY = 30
SERVICENOW_FIRST = 10      # seconds that a new alert waits for ServiceNow before the agent shows it anyway
NO_USER = "00" * 16 + ":" + "00" * 64      # checked for unknown names, so that timing does not reveal them


def runner(**msg) -> dict:
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(45)
            s.connect(RUNNER)
            s.sendall(json.dumps(msg).encode() + b"\n")
            return json.loads(s.makefile().readline())
    except (OSError, ValueError):
        return {"ok": False, "message": "The runner is not answering."}


def phase(incident: dict) -> str:
    """Where an incident stands: open, working, checking, failed or resolved."""
    if incident["resolved"]:
        return "resolved"
    last = next((e["kind"] for e in reversed(incident["events"]) if e["kind"] in ("started", "done", "failed", "not_fixed")), None)
    return {"started": "working", "done": "checking", "failed": "failed", "not_fixed": "failed"}.get(last, "open")


def describe(incident: dict) -> dict:
    """An incident as the page needs it, with its workaround and report."""
    advice = incident["ai"] if incident["ai"] and incident["ai"]["action"] else incident["rule"]
    return {k: incident[k] for k in ("id", "opened", "resolved", "rule", "ai")} | {
        "tickets": tickets.describe(incident, phase(incident)),
        "servicenow": {k: {x: incident["sn"][k][x] for x in ("number", "url")} for k in ("incident", "problem") if k in incident["sn"]},
        "phase": phase(incident), "workaround": report.workaround(advice),
        "report": report.build(incident), "public_report": report.build(incident, public=True)}


def public_message(a: dict) -> str:
    """Results in the agent's own words. A failure can quote a program, and versions tell an attacker what to try."""
    if a["event"] == "finished" and not a["ok"]:
        return ""
    return re.sub(r"\bv?\d+\.\d+\.\d+\S*?(?=[,.;]?(\s|$))", "(version hidden)", a["message"] or "")


def public_view(view: dict) -> dict:
    """What read-only visitors see: the same pages as an operator. Copies only named fields, so new data stays private until someone adds it here."""
    sn = view["servicenow"]
    f = view["facts"]
    tidy = lambda x: None if x is None else round(x)       # noqa: E731
    fixed = ("kind", "env", "title", "summary", "next_step", "action")
    return {
        "time": view["time"],
        "status": {"monitoring_ok": f["monitoring_ok"], "maintenance": f["maintenance"], "database_up": f["database_up"],
                   "database_starting": f["database_starting"],
                   "cpu_percent": tidy(f["cpu_percent"]), "memory_percent": tidy(f["memory_percent"]), "ai_enabled": view["ai_enabled"],
                   **{e: {k: f[e][k] for k in ("healthy", "wanted", "ready")} for e in policy.ENVS}},
        "found": [{k: d[k] for k in fixed} for d in view["found"]],
        "incidents": [{"id": i["id"], "opened": i["opened"], "resolved": i["resolved"],
                       "rule": {k: i["rule"][k] for k in fixed}, "phase": i["phase"], "workaround": i["workaround"], "tickets": i["tickets"],
                       "report": i["public_report"]} for i in view["incidents"] if i["rule"]["kind"] != "manual"],     # people type anything
        "trends": view["trends"],
        "activity": [{k: a[k] for k in ("time", "event", "title", "ok", "by", "seconds", "params")} | {"message": public_message(a)} for a in view["activity"]],
        "verdicts": view["verdicts"],
        "servicenow": {"enabled": sn["enabled"], "last_ok": sn["last_ok"], "error": "ServiceNow has a problem." if sn["error"] else ""},
    }


class Watcher:
    def __init__(self, store: Store, claude: Claude, servicenow: ServiceNow):
        self.store, self.claude, self.servicenow = store, claude, servicenow
        self.view: dict = {}
        self.facts = Facts(monitoring_ok=False)
        self.lock, self.ticket_lock = threading.Lock(), threading.Lock()

    def refresh(self):
        with self.lock:
            r = runner(op="state")
            state = r.get("state") or {}
            self.facts = collect(bool(state.get("maintenance")), r)
            found = by_rules(self.facts)
            opened = self.store.update(found, facts=self.facts.model_dump_json())
            if opened:
                self.servicenow_first()
            activity = [{"time": a["time"], "event": a["event"], "ok": a.get("ok"), "by": a.get("by"), "message": a.get("message"),
                         "seconds": a.get("seconds"), "params": a.get("params"),
                         "title": policy.ACTIONS[a["action"]].title if a["action"] in policy.ACTIONS else "Unknown action"}
                        for a in reversed(r.get("history") or [])]
            self.view = {
                "time": time.time(), "facts": self.facts.model_dump(), "found": [d.model_dump() for d in found],
                "incidents": [describe(i) for i in self.store.latest()], "trends": trends(),
                "servicenow": self.servicenow.status(), "activity": activity, "ai_enabled": self.claude.enabled,
                "job": r.get("job"), "runner_ok": bool(r.get("ok")), "backup_timer": r.get("backup_timer"),
                "verdicts": self.verdicts(state) if state else {},
            }
            public = DATA / "public"
            public.mkdir(exist_ok=True)
            tmp = public / "snapshot.tmp"
            tmp.write_text(json.dumps(public_view(self.view)))
            tmp.chmod(0o644)
            tmp.replace(public / "snapshot.json")
        for incident_id, d in opened:
            r = runner(op="evidence", kind=d.kind, env=d.env, since=time.time() - 1200, until=time.time())
            if r.get("evidence"):
                self.store.add_evidence(incident_id, r["evidence"])
        for incident_id, d in opened:          # outside the lock: this can take a minute
            better = self.claude.explain(self.facts, d)
            if better:
                self.store.add_ai(incident_id, better)

    def follow(self, incident_id: int, job_id: int, title: str):
        """Record how a workaround ended, then look again at once."""
        for _ in range(900):
            time.sleep(2)
            r = runner(op="state")
            done = r.get("job") or {}
            if r.get("ok") and not (done.get("id") == job_id and done.get("running")):
                break
        else:
            done = {}
        if done.get("id") != job_id:       # the runner restarted: its audit file still knows
            done = next((a for a in reversed(r.get("history") or []) if a.get("id") == job_id and a["event"] == "finished"), {})
        if done.get("ok"):
            self.store.event(incident_id, "done", f"{title} finished in {done.get('seconds', 0):.0f} seconds. Waiting for monitoring to confirm")
        else:
            self.store.event(incident_id, "failed", f"{title} failed: {done.get('message') or 'no result'}", f"{title} failed")
        self.refresh()

    def sync_tickets(self):
        with self.ticket_lock:                 # reading the state inside the lock keeps two syncs from doing the same step
            try:
                waiting = self.store.to_sync()
                self.servicenow.run([describe(i) for i in waiting], {i["id"]: i["sn"] for i in waiting}, self.store.save_sync)
            except Exception:                  # tickets must never stop the agent
                log.exception("ServiceNow sync failed")

    def servicenow_first(self):
        """Give ServiceNow a new alert before the agent shows it. A slow ServiceNow never hides an alert: the sync goes on in the background."""
        if self.servicenow.enabled:
            sending = threading.Thread(target=self.sync_tickets, daemon=True)
            sending.start()
            sending.join(SERVICENOW_FIRST)

    def sync_loop(self):
        while self.servicenow.enabled:
            self.sync_tickets()
            time.sleep(15)

    @staticmethod
    def verdicts(state):
        """For greying out buttons. The runner decides again for itself."""
        s = policy.State(**{k: v for k, v in state.items() if k in policy.State.__dataclass_fields__})
        out = {}
        for a in policy.ACTIONS.values():
            for env in (policy.ENVS if "env" in a.params else ("",)):
                params = {"env": env} if env else {}
                if "replicas" in a.params:
                    params = {"replicas": 1 if s.replicas.get("prod") != 1 else 2}
                if "version" in a.params:
                    params = {"version": "v0.0.0"}
                v = policy.evaluate(a.name, params, s)
                out[f"{a.name}:{env}"] = {"allowed": v.allowed, "reason": v.reason}
        return out

    def loop(self):
        while True:
            try:
                self.refresh()
            except Exception:                  # the watch loop must outlive any single failure
                log.exception("Refresh failed")
            time.sleep(EVERY)


def verify(username, password):
    users = json.loads(USERS.read_text())
    return check_password(password, users.get(username, NO_USER)) and username in users


class ActionRequest(BaseModel):
    action: str = Field(max_length=40)
    params: dict[str, str | int] = Field(default_factory=dict, max_length=4)
    confirm: str = Field(default="", max_length=40)
    proposed: bool = False
    incident: int | None = None


def _text(least, most):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=least, max_length=most, pattern=r"^[^\x00-\x08\x0b-\x1f\x7f]*$")]


class NewIncident(BaseModel):
    title: _text(4, 120)
    description: _text(4, 2000)
    env: Literal["prod", "dev"] | None = None
    category: Literal["Software", "Database", "Hardware", "Network"] = "Software"
    impact: Literal[1, 2, 3] = 2
    urgency: Literal[1, 2, 3] = 2


class Resolution(BaseModel):
    cause: _text(4, 1000)
    fix: _text(4, 1000)


class Question(BaseModel):
    text: str = Field(min_length=2, max_length=500)


app, session = make_app(operator=True, hosts=os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(","),
                        verify=verify, secure_cookie=False)
watcher: Watcher | None = None


@asynccontextmanager
async def lifespan(_app):
    global watcher
    watcher = Watcher(Store(DATA / "agent.db"), Claude(), ServiceNow())
    for i in watcher.store.latest():
        if phase(i) == "working":
            watcher.store.event(i["id"], "failed", "The console restarted during the workaround. See Activity for its result")
    threading.Thread(target=watcher.loop, daemon=True).start()
    threading.Thread(target=watcher.sync_loop, daemon=True).start()
    yield


app.router.lifespan_context = lifespan


def status(_: str = Depends(session)):
    return watcher.view


def act(body: ActionRequest, user: str = Depends(session)):
    action = policy.ACTIONS.get(body.action)
    if action and action.causes_outage and body.confirm != "STOP":
        raise HTTPException(400, "Type STOP to confirm.")
    incident = watcher.store.get(body.incident) if body.incident else None
    if body.incident:
        plan = describe(incident)["workaround"] if incident and not incident["resolved"] else {}
        if (plan.get("action"), plan.get("params")) != (body.action, body.params):
            raise HTTPException(409, "This incident has changed. Look at it again before you act.")
    by = "agent proposal, approved by operator" if body.proposed else "operator"
    log.info("%s asked for %s", user, body.action if action else "an unknown action")
    result = runner(op="run", action=body.action, params=body.params, by=by)
    if incident:
        title = describe(incident)["workaround"]["title"]
        if result.get("ok"):
            watcher.store.event(incident["id"], "started", f"{user} started the workaround: {title}", f"An operator started the workaround: {title}")
            threading.Thread(target=watcher.follow, args=(incident["id"], result.get("id"), title), daemon=True).start()
        else:
            watcher.store.event(incident["id"], "refused", f"The safety gate refused {title}: {result.get('message')}", f"The safety gate refused: {title}")
    if not result.get("ok"):
        raise HTTPException(409, result.get("message", "Refused."))
    return result


def acknowledge(incident_id: int, user: str = Depends(session)):
    if not watcher.store.acknowledge(incident_id, user):
        raise HTTPException(409, "This alert is over or was already acknowledged.")
    watcher.refresh()
    return {"ok": True}


def create_incident(body: NewIncident, user: str = Depends(session)):
    d = Diagnosis(kind="manual", env=body.env, title=body.title, summary=body.description, evidence=[], confidence="low", action=None, replicas=None,
                  next_step="Find the cause, solve it, then resolve this incident.")
    number = watcher.store.create(d, body.model_dump(include={"category", "impact", "urgency"}), user)
    watcher.servicenow_first()
    watcher.refresh()
    return {"id": number}


def resolve(incident_id: int, body: Resolution, user: str = Depends(session)):
    if not watcher.store.resolve(incident_id, body.cause, body.fix, user):
        raise HTTPException(409, "Only an open incident that a person created can be resolved by hand. The others close when monitoring confirms recovery.")
    watcher.refresh()
    return {"ok": True}


def job(_: str = Depends(session)):
    return runner(op="state").get("job") or {}


def report_pdf(incident_id: int, _: str = Depends(session)):
    incident = watcher.store.get(incident_id)
    if not incident:
        raise HTTPException(404, "Unknown incident.")
    return pdf_response(report.build(incident))


def refresh(_: str = Depends(session)):
    watcher.refresh()
    return watcher.view


def ask(body: Question, _: str = Depends(session)):
    if not watcher.claude.enabled:
        raise HTTPException(503, "Questions need a Claude API key on the server. The buttons work without one.")
    d = watcher.claude.answer(watcher.facts, body.text)
    if d is None:
        raise HTTPException(502, "Claude did not give a usable answer. Nothing was changed.")
    return {**d.model_dump(), "params": d.params()}


static = app.router.routes.pop()               # keep the static files last: they match every path
app.get("/api/status")(status)
app.get("/api/job")(job)
app.get("/api/incidents/{incident_id}/report.pdf")(report_pdf)
app.post("/api/actions")(act)
app.post("/api/incidents")(create_incident)
app.post("/api/incidents/{incident_id}/acknowledge")(acknowledge)
app.post("/api/incidents/{incident_id}/resolve")(resolve)
app.post("/api/refresh")(refresh)
app.post("/api/ask")(ask)
app.router.routes.append(static)
