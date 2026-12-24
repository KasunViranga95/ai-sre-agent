"""Made-up situations for trying the agent safely. It runs the real rules and the real policy on invented data."""
from __future__ import annotations

import time

from . import policy, report
from .diagnose import by_rules
from .facts import AppFacts, Facts

_ok = {"healthy": True, "wanted": 2, "ready": 2, "restarts_1h": 0, "minutes_since_release": 4000}


def _facts(prod=None, dev=None, **kw):
    base = dict(database_up=True, cpu_percent=5, memory_percent=62, disk_percent=49, hours_since_backup=9)
    return Facts(prod=AppFacts(**{**_ok, **(prod or {})}),
                 dev=AppFacts(**{**_ok, "wanted": 1, "ready": 1, **(dev or {})}), **{**base, **kw})


_down = {"healthy": False, "ready": 0}
_off = {"healthy": False, "wanted": 0, "ready": 0}
S = policy.State
SCENARIOS = {
    "healthy": ("A normal day", _facts(), S()),
    "database_down": ("The database stops unexpectedly", _facts(
        _down, _down, database_up=False, alerts=["OracleDown", "OracleListenerDown"],
        muted_alerts=["AppDown dev", "AppDown prod"]), S(database_up=False)),
    "starting": ("The database was just started", _facts(database_up=False, database_starting=True), S()),
    "maintenance": ("Everything is stopped for maintenance", _facts(
        _off, _off, database_up=False, maintenance=True, alerts=["OracleDown"], muted_alerts=["AppDown prod"]),
        S(database_up=False, maintenance=True, replicas={"prod": 0, "dev": 0})),
    "bad_release": ("Production breaks after a release",
                    _facts({**_down, "ready": 1, "minutes_since_release": 6}, alerts=["AppDown prod"]), S()),
    "out_of_memory": ("A copy runs out of memory",
                      _facts({**_down, "ready": 1, "out_of_memory": True, "restarts_1h": 4}, alerts=["PodOOMKilled"]), S()),
    "unhealthy": ("Dev hangs for no clear reason", _facts(dev=_down, alerts=["AppDown dev"]), S()),
    "low_memory": ("The server is short of memory", _facts(memory_percent=94, alerts=["HostMemoryLow"]), S(free_memory_mb=460)),
    "backup": ("A backup is running", _facts(), S(backup_running=True)),
    "blind": ("Monitoring is down", Facts(monitoring_ok=False), S()),
    "kill_switch": ("The kill switch is on", _facts(dev=_down), S(kill_switch=True)),
}


MADE_UP = {"database_down": [{"time": None, "source": "Database alert log", "code": "db_terminated", "text": "Oracle ended itself because of an internal error"},
                             {"time": None, "source": "Database alert log", "code": "ora", "text": "Error ORA-00600, 2 times"}],
           "bad_release": [{"time": None, "source": "Application log", "code": "app_error", "text": "BeanCreationException, 6 times in one copy"}],
           "out_of_memory": [{"time": None, "source": "Kubernetes", "code": "pod_ended", "text": "A copy used more memory than its limit and was ended (exit code 137)"}]}


def example(d, facts, state):
    """The incident this situation would create, its workaround and the report after it, with made-up times."""
    rule, now = d.model_dump(), time.time()
    plan = report.workaround(rule)
    verdict = policy.evaluate(plan["action"], plan["params"], state) if plan["action"] else None
    events = [(0, "opened", f"Problem confirmed by two checks: {d.title}")]
    if verdict and verdict.allowed:
        events += [(70, "started", f"An operator started the workaround: {plan['title']}"),
                   (124, "done", f"{plan['title']} finished in 54 seconds. Waiting for monitoring to confirm"),
                   (190, "resolved", "Two checks confirmed recovery")]
    elif verdict:
        events += [(70, "refused", f"The safety gate refused {plan['title']}: {verdict.reason}")]
    start = now - 200
    incident = {"id": 0, "opened": start, "resolved": start + 190 if events[-1][1] == "resolved" else None, "rule": rule, "ai": None,
                "facts": facts.model_dump(), "evidence": MADE_UP.get(d.kind, []), "events": [{"time": start + t, "kind": k, "text": x, "public": x} for t, k, x in events]}
    return {"workaround": plan, "allowed": verdict.allowed if verdict else None, "reason": verdict.reason if verdict else "",
            "report": {**report.build(incident), "simulated": True}}


def listing():
    out = []
    for key, (title, facts, state) in SCENARIOS.items():
        found = by_rules(facts)
        problem = found[0].kind not in ("healthy", "planned_stop", "starting")
        out.append({"id": key, "title": title, "diagnosis": [d.model_dump() for d in found],
                    "example": example(found[0], facts, state) if problem else None})
    return out


def check(scenario, action, params):
    if scenario not in SCENARIOS:
        return None
    v = policy.evaluate(action, params, SCENARIOS[scenario][2])
    return {"allowed": v.allowed, "reason": v.reason}
