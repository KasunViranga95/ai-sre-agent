"""Optional one-way link to ServiceNow: alert -> incident -> problem with the RCA attached.

ServiceNow never controls this agent. Each step is saved, so a lost connection continues where it stopped,
and a ticket is looked up before it is created, so a retry makes no duplicate.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import pdf

INSTANCE = re.compile(r"https://[a-z0-9-]{2,60}\.service-now\.com")


class SyncError(Exception):
    """everything: the whole connection has a problem, not only one ticket."""
    def __init__(self, message, everything=False):
        super().__init__(message)
        self.everything = everything


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None                     # a redirect would carry the credentials to another address


class ServiceNow:
    def __init__(self, env=os.environ, opener=None):
        self.instance = env.get("SERVICENOW_INSTANCE", "").strip().rstrip("/")
        user, password, key = (env.get("SERVICENOW_" + k, "") for k in ("USER", "PASSWORD", "API_KEY"))
        self.auth = {"x-sn-apikey": key} if key else \
            {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()} if user and password else {}
        self.close_code = env.get("SERVICENOW_CLOSE_CODE", "Solution provided")
        self.group = env.get("SERVICENOW_ASSIGNMENT_GROUP", "")
        self.send_events = env.get("SERVICENOW_EVENTS") == "1"
        self.problem = ""
        if self.instance and not INSTANCE.fullmatch(self.instance):
            self.problem = "SERVICENOW_INSTANCE must look like https://NAME.service-now.com"
        elif self.instance and not self.auth:
            self.problem = "The ServiceNow user or key is missing"
        self.enabled = bool(self.instance and self.auth and not self.problem)
        self.opener = opener or urllib.request.build_opener(_NoRedirect)
        self.error, self.last_ok, self.retry_at, self.failures = "", 0.0, 0.0, 0
        self.stuck: dict[int, tuple[int, float, str]] = {}      # ticket -> failures, when to try again, error

    def status(self) -> dict:
        return {"enabled": self.enabled, "error": self.problem or self.error, "last_ok": self.last_ok, "instance": self.instance}

    def _call(self, method, path, query=None, body=None, content_type="application/json"):
        url = f"{self.instance}{path}" + ("?" + urllib.parse.urlencode(query) if query else "")
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method,
                                         headers={"Accept": "application/json", "Content-Type": content_type, "User-Agent": "sre-agent", **self.auth})
        try:
            with self.opener.open(request, timeout=20) as r:
                return json.loads(r.read() or b"{}").get("result")
        except urllib.error.HTTPError as e:
            hint = {401: "sign-in refused", 403: "the user has no permission", 404: "not found, the instance may be asleep"}.get(e.code, "")
            raise SyncError(f"ServiceNow answered {e.code}" + (f": {hint}" if hint else ""), e.code in (401, 404, 429) or e.code >= 500) from None
        except urllib.error.URLError:
            raise SyncError(f"Cannot reach {self.instance}. Check that this is your own address and that the instance is awake", True) from None
        except (OSError, ValueError, AttributeError) as e:
            raise SyncError(f"ServiceNow did not give a usable answer ({type(e).__name__})", True) from None

    def _find_or_create(self, table, correlation, fields) -> dict:
        found = self._call("GET", f"/api/now/table/{table}", {"sysparm_query": f"correlation_id={correlation}",
                                                              "sysparm_fields": "sys_id,number", "sysparm_limit": 1})
        r = found[0] if found else self._call("POST", f"/api/now/table/{table}", body={
            **fields, "correlation_id": correlation, "correlation_display": "AI SRE Agent",
            **({"assignment_group": self.group} if self.group else {})})
        if not isinstance(r, dict) or not re.fullmatch(r"[0-9a-f]{32}", str(r.get("sys_id"))):
            raise SyncError("ServiceNow did not return a ticket")
        return {"sys_id": r["sys_id"], "number": str(r.get("number", ""))[:40], "url": f"{self.instance}/{table}.do?sys_id={r['sys_id']}"}

    def _event(self, view, severity):
        t = view["tickets"]
        self._call("POST", "/api/global/em/jsonv2", body={"records": [{
            "source": "AI SRE Agent", "event_class": "sre-agent", "node": t["service"], "resource": t["category"], "type": view["rule"]["kind"],
            "severity": str(severity), "message_key": t["alert"] + f"-{int(view['opened'])}", "description": view["rule"]["title"],
            "additional_info": json.dumps({"incident": t["incident"]})}]})

    def sync(self, view: dict, state: dict, save) -> bool:
        """Bring one incident up to date. save(state) is called after each step. Returns True when nothing is left to do."""
        t, r, rule = view["tickets"], view["report"], view["rule"]
        rank = {"High": "1", "Medium": "2", "Low": "3"}
        if self.send_events and t["alert"] and not state.get("event"):
            self._event(view, int(t["priority"][0]) if t["priority"][0] in "1234" else 4)
            state["event"] = "sent"
            save(state)
        if not state.get("problem"):
            state["problem"] = self._find_or_create("problem", f"sre-agent-{t['problem']}", {
                "short_description": f"Root cause: {rule['title']}", "description": r["cause"],
                "impact": rank[t["impact"]], "urgency": rank[t["urgency"]]})
            save(state)
        if not state.get("incident"):
            state["incident"] = self._find_or_create("incident", f"sre-agent-{t['incident']}-{int(view['opened'])}", {
                "short_description": rule["title"], "category": t["category"].lower(),
                "description": f"{r['what_happened']}\n\nImpact: {r['impact']}\nService: {t['service']}\n"
                               f"Agent reference: {t['alert'] or 'Reported by a person'} / {t['incident']}",
                "impact": rank[t["impact"]], "urgency": rank[t["urgency"]], "problem_id": state["problem"]["sys_id"]})
            save(state)
        incident = f"/api/now/table/incident/{state['incident']['sys_id']}"
        new = r["timeline"][state.get("events", 0):]
        if new:
            self._call("PATCH", incident, body={"work_notes": "\n".join(f"{pdf.stamp(e['time'])}: {e['text']}" for e in new)})
            state["events"] = len(r["timeline"])
            save(state)
        if not view["resolved"]:
            if t["state"] == "In Progress" and not state.get("in_progress"):
                self._call("PATCH", incident, body={"state": "2"})
                state["in_progress"] = True
                save(state)
            return False
        if not state.get("closed"):
            answer = self._call("PATCH", incident, body={"state": "6", "close_code": self.close_code,
                                                         "close_notes": f"{r['fix']}\nRoot cause: {r['cause']}"}) or {}
            if str(answer.get("state")) not in ("6", "7"):      # it can answer 200 and still not close the ticket
                raise SyncError("ServiceNow did not close the incident. Check SERVICENOW_CLOSE_CODE")
            state["closed"] = True
            save(state)
        if not state.get("rca"):
            self._call("PATCH", f"/api/now/table/problem/{state['problem']['sys_id']}", body={
                "cause_notes": r["cause"], "fix_notes": r["fix"], "workaround": view["workaround"]["title"],
                "work_notes": "Corrective and preventive actions:\n" + "\n".join(f"- {a['text']}" for a in r["actions"])})
            state["rca"] = True
            save(state)
        if not state.get("pdf"):
            self._call("POST", "/api/now/attachment/file", {"table_name": "problem", "table_sys_id": state["problem"]["sys_id"],
                                                            "file_name": f"{t['incident']}-RCA.pdf"}, pdf.build(r), "application/pdf")
            state["pdf"] = True
            save(state)
        if state.get("event") == "sent":
            self._event(view, 0)
            state["event"] = "cleared"
            save(state)
        return True

    @staticmethod
    def _later(failures):
        return time.time() + min(900, 30 * 2 ** failures)

    def run(self, views: list[dict], states: dict, save):
        """Sync a list of incidents. After an error, wait longer each time, up to 15 minutes. One bad ticket does not hold up the others."""
        if not self.enabled or time.time() < self.retry_at:
            return
        self.stuck = {i: s for i, s in self.stuck.items() if i in states}
        for view in views:
            i, state = view["id"], states[view["id"]]
            failures, again, _ = self.stuck.get(i, (0, 0.0, ""))
            if time.time() < again:
                continue
            try:
                if self.sync(view, state, lambda s, i=i: save(i, s)):
                    state["done"] = True
                    save(i, state)
                self.stuck.pop(i, None)
                self.last_ok = time.time()
            except SyncError as e:
                if e.everything:
                    self.failures += 1
                    self.error, self.retry_at = str(e), self._later(self.failures)
                    return
                self.stuck[i] = (failures + 1, self._later(failures + 1), f"{view['tickets']['incident']}: {e}")
        self.failures, self.last_ok = 0, self.last_ok if self.stuck else time.time()
        self.error = next((s[2] for s in self.stuck.values()), "")

    def check(self) -> list[str]:
        """Read-only test of the login. Returns notes for the person, or raises SyncError."""
        if not self.enabled:
            raise SyncError(self.problem or "Not set up")
        notes = []
        for table in ("incident", "problem"):
            if not isinstance(self._call("GET", f"/api/now/table/{table}", {"sysparm_limit": 1, "sysparm_fields": "sys_id"}), list):
                raise SyncError(f"ServiceNow did not give access to the {table} table")
            notes.append(f"Can read the {table} table")
        try:
            rows = self._call("GET", "/api/now/table/sys_choice", {
                "sysparm_query": "name=incident^element=close_code^inactive=false^language=en", "sysparm_fields": "value", "sysparm_limit": 50})
            codes = sorted({str(r["value"])[:60] for r in rows or []})
        except (SyncError, KeyError, TypeError):
            codes = []
        if not codes:
            notes.append("Could not read the resolution codes. If incidents do not close, set SERVICENOW_CLOSE_CODE")
        elif self.close_code in codes:
            notes.append(f"Resolution code '{self.close_code}' exists")
        else:
            notes.append(f"WARNING: resolution code '{self.close_code}' does not exist. Set SERVICENOW_CLOSE_CODE to one of: {', '.join(codes)}")
        return notes


if __name__ == "__main__":
    try:
        print("\n".join(ServiceNow().check()))
    except SyncError as e:
        raise SystemExit(f"Problem: {e}") from None
