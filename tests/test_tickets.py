"""Acknowledging alerts, and incidents that a person creates."""
import json

import pytest
from test_web import H, console, sign_in, viewer  # noqa: F401  (fixtures)

NEW = {"title": "Invoices print twice", "description": "Reported by the finance team.", "env": "prod", "category": "Software", "impact": 2, "urgency": 1}
DONE = {"cause": "The print button could be clicked twice.", "fix": "The button now waits."}


def first(c, i=None):
    return next(x for x in c.get("/api/status").json()["incidents"] if i is None or x["id"] == i)


@pytest.fixture
def ready(console):  # noqa: F811
    from sre_agent import console as c
    c.watcher.refresh()
    c.watcher.refresh()
    sign_in(console, "admin", "correct horse")
    return console


def test_an_alert_is_acknowledged_once(ready, tmp_path):
    before = first(ready)
    assert (before["tickets"]["alert_state"], before["tickets"]["state"]) == ("Active", "New")
    url = f"/api/incidents/{before['id']}/acknowledge"
    assert ready.post(url, json={}, headers=H).status_code == 200
    after = first(ready)
    assert (after["tickets"]["alert_state"], after["tickets"]["state"]) == ("Acknowledged", "In Progress")
    assert after["report"]["metrics"]["acknowledge"] >= 0 and after["resolved"] is None
    assert ready.post(url, json={}, headers=H).status_code == 409 and ready.post("/api/incidents/999/acknowledge", json={}, headers=H).status_code == 409
    public = (tmp_path / "public" / "snapshot.json").read_text()
    assert "An operator acknowledged" in public and "admin" not in public


def test_life_of_an_incident_a_person_creates(ready, tmp_path):
    from sre_agent import console as c
    i = ready.post("/api/incidents", json=NEW, headers=H).json()["id"]
    t = first(ready, i)["tickets"]
    assert (t["alert"], t["priority"], t["state"], t["service"]) == ("", "2 - High", "New", "Mini ERP (production)")
    for _ in range(4):                       # monitoring never closes it
        c.watcher.refresh()
    assert first(ready, i)["resolved"] is None
    assert ready.get(f"/api/incidents/{i}/report.pdf").content.startswith(b"%PDF")
    assert ready.post(f"/api/incidents/{i}/acknowledge", json={}, headers=H).status_code == 409
    assert ready.post(f"/api/incidents/{i}/resolve", json=DONE, headers=H).status_code == 200
    r = first(ready, i)["report"]
    assert (r["cause"], r["fix"], r["tickets"]["state"]) == (DONE["cause"], DONE["fix"], "Resolved")
    assert ready.post(f"/api/incidents/{i}/resolve", json=DONE, headers=H).status_code == 409
    assert "Invoices" not in (tmp_path / "public" / "snapshot.json").read_text()


def test_a_measured_incident_cannot_be_closed_by_hand(ready):
    assert ready.post(f"/api/incidents/{first(ready)['id']}/resolve", json=DONE, headers=H).status_code == 409


@pytest.mark.parametrize("bad", [{"title": "  x  "}, {"title": "a" * 121}, {"impact": 0}, {"urgency": 4}, {"env": "x"}, {"category": "<b>"}, {"title": "abc\x00def"}])
def test_bad_incidents_are_refused(ready, bad):
    assert ready.post("/api/incidents", json={**NEW, **bad}, headers=H).status_code == 422


@pytest.mark.parametrize("path", ["", "/1/acknowledge", "/1/resolve"])
def test_nobody_else_can_change_tickets(console, viewer, path):  # noqa: F811
    assert console.post("/api/incidents" + path, json=NEW | DONE, headers=H).status_code == 401
    sign_in(console, "admin", "correct horse")
    assert console.post("/api/incidents" + path, json=NEW | DONE).status_code == 403      # a request from another website
    sign_in(viewer, "demo", "demo-readonly")
    assert viewer.post("/api/incidents" + path, json=NEW | DONE, headers=H).status_code in (404, 405)


def test_servicenow_gets_the_acknowledgement_and_the_manual_incident(tmp_path):
    from test_servicenow import ENV, Fake, go, store_with

    from sre_agent import servicenow
    from sre_agent.diagnose import Diagnosis
    fake, s = Fake(), store_with(tmp_path)
    link = servicenow.ServiceNow({**ENV, "SERVICENOW_EVENTS": "1"}, fake)
    s.acknowledge(1, "admin")
    n = s.create(Diagnosis(kind="manual", env=None, title="By hand", summary="Seen by a person", evidence=[], confidence="low", action=None, replicas=None, next_step="x"),
                 {"category": "Network", "impact": 1, "urgency": 1}, "admin")
    go(link, s)
    measured, manual = fake.tables["incident"]
    assert link.error == "" and measured["state"] == "2" and "acknowledged" in measured["notes"][0]
    assert (manual["short_description"], manual["category"], manual["impact"], manual["state"]) == ("By hand", "network", "1", "1")
    assert len(fake.events) == 1              # a person's incident is not an alert
    s.resolve(n, "A loose cable", "Plugged it in", "admin")
    go(link, s)
    assert manual["state"] == "6" and "Plugged it in" in manual["close_notes"] and json.loads(json.dumps(fake.tables["problem"][1]))["cause_notes"] == "A loose cable"
