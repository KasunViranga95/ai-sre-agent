"""Builds the incident report and root cause analysis (RCA) from what was recorded.

It is written by fixed rules, so every incident gets one. Claude's analysis is added when it is available.
The report separates what was measured from what is only likely, and says what is still unknown.
"""
from __future__ import annotations

import re

from . import policy, tickets

NAMES = {"prod": "Production", "dev": "Dev"}
OFFLINE = {"database_down": "Production and dev were both offline.", "database_unclear": "Not certain. The app may have kept working."}
# kind -> (how to prevent it, what a person must do by hand when no action fits)
PLAYBOOK = {
    "cannot_tell": (["Watch the monitoring service itself from another machine."],
                    ["Check that Prometheus and Alertmanager are running.", "Check the disk: a full disk stops them."]),
    "database_down": (["Alert on the first failed database check.", "Keep a tested backup on another machine.",
                       "Turn maintenance on before planned stops."], ["Read the database alert log.", "Check the disk and memory."]),
    "database_unclear": (["Test the database monitoring login regularly."],
                         ["Restart the database monitoring service.", "Read the database alert log."]),
    "app_stopped": (["Stop the app through the agent, so that the reason is recorded."], ["Ask who stopped it."]),
    "bad_release": (["Keep each version in dev longer before production.", "Write database changes that also work with the previous version."],
                    ["Check that the previous version works with the current database.", "Choose Release a version and enter that version.",
                     "Watch the health check for 10 minutes."]),
    "out_of_memory": (["Raise the memory limit in a reviewed change.", "Record a memory dump when it happens, to find the leak."],
                      ["Compare memory use before and after the last release."]),
    "app_unhealthy": (["Save the app log before each restart.", "Add an alert for the earliest sign found in that log."],
                      ["Read the app log.", "Check connections to the database."]),
    "errors_or_slow": (["Add a limit on slow database queries.", "Load-test the slow page in dev."],
                       ["Find the slow page in the dashboard.", "Look for blocked database sessions."]),
    "disk_filling": (["Limit the size and age of logs.", "Alert earlier, at 75%."],
                     ["Find the largest new files.", "Remove old logs or images.", "Never delete database files."]),
    "memory_low": (["Close remote desktop sessions after use.", "Move non-essential services to another server."],
                   ["Close the remote desktop session.", "Scale production to 1 copy if memory is still short."]),
    "backup_missing": (["Alert when a backup is 26 hours old.", "Test a restore every month."], ["Read the backup log.", "Check the free disk space."]),
}


def workaround(d: dict) -> dict:
    """What to do now: one action with a button, or steps for a person."""
    prevent, manual = PLAYBOOK.get(d["kind"], ([], []))
    params = {}
    if d["action"] in ("start_app", "stop_app", "restart_app"):
        params = {"env": d["env"]}
    elif d["action"] == "scale_app":
        params = {"replicas": d["replicas"]}
    action = policy.ACTIONS.get(d["action"])
    if not action:
        return {"action": None, "params": {}, "title": "Needs a person", "text": d["next_step"], "steps": manual}
    where = f" ({NAMES[d['env']]})" if params.get("env") else ""
    return {"action": action.name, "params": params, "title": action.title + where, "text": d["next_step"],
            "steps": ["The safety gate checks the server's real state.", action.effect, "The agent waits until monitoring confirms recovery."]}


def _cause(d: dict, f: dict, evidence=(), public=False) -> tuple[str, str, list[str]]:
    """(root cause, confidence, what is still unknown)"""
    app = f.get(d["env"] or "prod") or {}
    boot, kind = f.get("server_minutes_up"), d["kind"]
    if kind == "manual":
        cause = f["manual"].get("cause")
        return (cause, "stated by a person", []) if cause else ("Not known yet.", "low", ["The root cause."])
    seen = {e["code"]: e for e in evidence}
    who = lambda code: "A person" if public else f"User '{seen[code]['user']}'"  # noqa: E731
    if kind == "database_down" and "manual_db" in seen:
        return f"{who('manual_db')} stopped the database with a command on the server. It did not crash.", "high", ["Why it was stopped without turning maintenance on."]
    if kind == "database_down" and "server_oom" in seen:
        return "The server ran out of memory, and Linux ended processes to recover.", "medium", ["Which program used the memory."]
    if kind == "database_down" and "db_terminated" in seen:
        return "Oracle hit an internal error and ended itself.", "high", ["What triggered the internal error. The database alert log has the details."]
    if kind == "app_stopped" and "manual_app" in seen:
        return (f"{who('manual_app')} set the number of copies to 0 with a command on the server, outside this agent. The app did not crash.", "high",
                ["Why it was stopped without turning maintenance on."])
    if kind == "database_down":
        if boot is not None and boot < 30:
            return "The server restarted, and the database did not come back with it.", "medium", ["Why the server restarted."]
        service = f.get("database_service")
        if service == "inactive":
            return ("The database service was stopped on the server by a normal stop command, outside this agent. It did not crash.", "high",
                    ["Who or what stopped it, and why."])
        if service == "failed":
            return "The database service failed to start or stop.", "high", ["The error, which is in the service log."]
        if service == "active":
            return ("Oracle stopped working while its service was still marked as running. That points to a crash or to a process that was ended.",
                    "medium", ["What ended the process. Check the database alert log and the memory use."])
        return "The database stopped answering.", "low", ["Whether it crashed or was stopped."]
    if kind == "app_stopped":
        return "The number of copies was set to 0. The app did not crash.", "high", ["Who changed it, and why."]
    if kind == "bad_release":
        return ("The newest version is the likely cause: the problem began within an hour of its release.", "medium",
                ["Which change in that version caused it."])
    if kind == "out_of_memory":
        return "A copy used more memory than its limit, so Kubernetes ended it.", "high", ["Whether it is a leak or the limit is too low."]
    if kind == "app_unhealthy":
        if (app.get("restarts_1h") or 0) >= 1:
            return "The app keeps restarting although the database is up.", "low", ["The error that ends it, which is in the app log."]
        return "The app runs but does not answer its health check, although the database is up.", "low", ["What it is waiting for."]
    if kind == "errors_or_slow":
        return "The app answers slowly or with errors, although its health check passes.", "low", ["Which page or query is slow."]
    if kind == "backup_missing":
        return "No backup has finished in more than 30 hours.", "high", ["Why the last backup did not run or finish."]
    if kind == "disk_filling":
        return "The disk is more than 85% full.", "high", ["Which files grew."]
    if kind == "memory_low":
        return "Programs on the server use more than 92% of its memory.", "high", ["Which program grew."]
    if kind == "cannot_tell":
        return "The monitoring services did not answer, so the agent could not see the system.", "medium", ["Whether anything else was wrong."]
    return d["summary"], d["confidence"], ["The exact trigger."]


GAP = {
    "database_down": "There is one database and no standby, so any stop is an outage.",
    "app_stopped": "Administrators can stop the app directly, without approval or a recorded reason.",
    "bad_release": "The version had passed dev, so the checks there did not catch it.",
    "out_of_memory": "Kubernetes ends a copy at its limit. Nothing warned earlier.",
    "backup_missing": "A missed backup is not repeated automatically.",
}


def _metrics(incident, evidence) -> dict:
    """Times that companies track. 'began' is known only when a log shows the moment."""
    causes = [e["time"] for e in evidence if e["time"] and e["code"] in ("manual_app", "manual_db", "server_oom", "db_terminated", "db_shutdown", "pod_ended")]
    opened, resolved = incident["opened"], incident["resolved"]
    began = max((t for t in causes if t <= opened), default=None)
    started = next((e["time"] for e in incident["events"] if e["kind"] == "started"), None)
    seen = next((e["time"] for e in incident["events"] if e["kind"] == "acknowledged"), None)
    return {"began": began, "detect": opened - began if began else None, "respond": started - opened if started else None,
            "acknowledge": seen - opened if seen else None,
            "restore": resolved - (began or opened) if resolved else None}


def _measured(d: dict, f: dict) -> list[str]:
    out = list(d.get("evidence") or [])
    for key, text in (("memory_percent", "Server memory: {:.0f}%"), ("cpu_percent", "Server CPU: {:.0f}%"), ("disk_percent", "Disk: {:.0f}%")):
        if f.get(key) is not None:
            out.append(text.format(f[key]))
    since = (f.get(d["env"] or "prod") or {}).get("minutes_since_release")
    if since is not None:
        out.append(f"Time since the last release: {since / 60:.0f} hours" if since >= 120 else f"Time since the last release: {since:.0f} minutes")
    return list(dict.fromkeys(out))


def build(incident: dict, *, public=False) -> dict:
    """incident: id, opened, resolved, rule, ai, facts, events. The public version leaves out the names of people."""
    hide = lambda text: re.sub(r"\b[Uu]ser '[^']*'", "A person", text) if public else text  # noqa: E731
    rule, ai, facts = incident["rule"], incident["ai"], incident["facts"] or {}
    found = incident.get("evidence") or []
    cause, confidence, unknown = _cause(rule, facts, found, public)
    prevent, _ = PLAYBOOK.get(rule["kind"], ([], []))
    where = NAMES.get(rule["env"], "")
    impact = OFFLINE.get(rule["kind"]) or {
        "app_stopped": f"{where} was offline.", "app_unhealthy": f"{where} was offline or partly working.",
        "bad_release": f"{where} was offline or partly working.", "out_of_memory": f"{where} was slower or briefly offline.",
        "errors_or_slow": f"{where} was slow or returned errors.", "backup_missing": "No outage. A failure would have lost more data than planned.",
    }.get(rule["kind"], "No outage was measured.")
    if not incident["events"]:           # from before timelines were recorded
        times = [("opened", incident["opened"], "Problem confirmed"), ("resolved", incident["resolved"], "Recovery confirmed")]
        incident = incident | {"events": [{"kind": k, "time": t, "text": x, "public": x} for k, t, x in times if t], "old": True}
    finished = [e for e in incident["events"] if e["kind"] in ("done", "failed")]
    if finished and incident["resolved"]:
        fix = "A workaround ran, and monitoring then confirmed recovery." if finished[-1]["kind"] == "done" else \
              "The workaround failed. The system recovered in another way."
    elif finished:
        fix = "A workaround ran. Monitoring has not confirmed recovery yet." if finished[-1]["kind"] == "done" else "The workaround failed."
    else:
        fix = "It recovered without an action from this agent." if incident["resolved"] else "Nothing has been done yet."
    if rule["kind"] == "manual":
        impact = "As rated by the person who reported it. Monitoring did not measure it."
        fix = facts["manual"].get("fix") or "Not solved yet."
    if incident.get("old"):
        fix = "Not recorded. This incident is older than the timeline feature."
    events = [{"time": e["time"], "kind": e["kind"], "text": e["public"] if public else e["text"]} for e in incident["events"]]
    plan = workaround(ai if ai and ai["action"] else rule)
    evidence = [{"time": e["time"], "source": e["source"], "text": hide(e["text"])} for e in found] + \
        [{"time": None, "source": "Monitoring", "text": hide(x)} for x in _measured(rule, facts)]
    # What the logs show belongs in the story.
    events = sorted([{"time": e["time"], "kind": "evidence", "text": hide(e["text"])} for e in found
                     if e["time"] and (e["time"] <= incident["opened"])] + events, key=lambda e: e["time"])
    whys = [("What was reported?" if rule["kind"] == "manual" else "Why was the service affected?", rule["summary"]), ("Why did that happen?", cause)]
    if rule["kind"] in GAP:
        whys.append(("Why could it happen?", GAP[rule["kind"]]))
    whys.append(("What is behind it?", "Not known yet: " + unknown[0] if unknown else "Nothing further."))
    phase = "open" if not [e for e in incident["events"] if e["kind"] == "started"] else "working"
    return {
        "id": incident["id"], "title": rule["title"], "opened": incident["opened"], "resolved": incident["resolved"], "public": public,
        "what_happened": rule["summary"], "impact": impact, "cause": cause, "confidence": confidence, "unknown": unknown,
        "evidence": evidence, "timeline": events, "fix": fix, "workaround": plan["title"], "whys": whys,
        "actions": [{"type": "Corrective", "text": "Find out: " + u[0].lower() + u[1:]} for u in unknown] + [{"type": "Preventive", "text": x} for x in prevent],
        "data_loss": "Not checked automatically" if rule["kind"].startswith("database") or rule["kind"] == "manual" else "None expected",
        "metrics": _metrics(incident, found), "tickets": tickets.describe(incident, phase),
        "ai": None if not ai else {"summary": hide(ai["summary"]), "evidence": [hide(e) for e in ai["evidence"]], "next_step": hide(ai["next_step"])},
    }
