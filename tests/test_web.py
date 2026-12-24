import json

import pytest
from fastapi.testclient import TestClient

H = {"X-Requested-With": "sre-agent"}


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    from sre_agent import viewer as v
    monkeypatch.setattr(v, "SNAPSHOT", tmp_path / "snapshot.json")
    (tmp_path / "snapshot.json").write_text('{"time": 1}')
    return TestClient(v.app, base_url="https://localhost")


@pytest.fixture
def console(tmp_path, monkeypatch):
    from sre_agent import console as c
    from sre_agent.web import hash_password
    (tmp_path / "users.json").write_text(json.dumps({"admin": hash_password("correct horse")}))
    monkeypatch.setattr(c, "USERS", tmp_path / "users.json")
    monkeypatch.setattr(c, "DATA", tmp_path)
    sent = []

    def fake(**msg):
        sent.append(msg)
        return {"ok": True, "state": {}, "job": {}, "history": []}
    monkeypatch.setattr(c, "runner", fake)
    monkeypatch.setattr(c, "collect", lambda *_: __import__("sre_agent.sandbox", fromlist=["x"]).SCENARIOS["database_down"][1])
    with TestClient(c.app, base_url="http://localhost") as client:
        client.sent = sent
        yield client


def sign_in(c, name, password):
    return c.post("/api/login", json={"username": name, "password": password}, headers=H).status_code


def test_viewer_needs_sign_in_and_demo_accounts_work(viewer):
    assert viewer.get("/api/status").status_code == 401
    assert sign_in(viewer, "demo", "wrong") == 401
    assert sign_in(viewer, "nobody", "") == 401 and sign_in(viewer, "nobody", "\0") == 401
    for name in ("demo", "recruiter"):
        assert sign_in(viewer, name, name + "-readonly") == 200
        assert viewer.get("/api/status").json() == {"time": 1}


def test_viewer_has_no_way_to_act(viewer):
    from sre_agent import viewer as v
    assert sign_in(viewer, "demo", "demo-readonly") == 200
    for path in ("/api/actions", "/api/ask", "/api/refresh", "/api/job"):
        assert viewer.post(path, json={"action": "stop_all", "confirm": "STOP"}, headers=H).status_code in (404, 405)
    writes = {r.path for r in v.app.routes if "POST" in (getattr(r, "methods", None) or ())}
    assert writes == {"/api/login", "/api/logout", "/api/sandbox"}
    assert not hasattr(v, "runner")


@pytest.mark.parametrize("cookie", ["", "demo", "demo|9999999999|bad", "admin|9999999999|", "|||", "demo|x|y", "é|1|é"])
def test_forged_sessions_fail(viewer, cookie):
    assert viewer.get("/api/status", headers={"Cookie": f"sre_session={cookie}".encode()}).status_code == 401


def test_sandbox(viewer):
    sign_in(viewer, "demo", "demo-readonly")
    r = viewer.post("/api/sandbox", json={"scenario": "database_down", "action": "delete the database"}, headers=H).json()
    assert r == {"allowed": False, "reason": "This action is not on the allowed list."}
    assert viewer.post("/api/sandbox", json={"scenario": "x", "action": "y"}, headers=H).status_code == 404


def test_other_sites_and_hosts_are_rejected(console):
    assert console.post("/api/login", json={"username": "admin", "password": "correct horse"}).status_code == 403
    assert console.get("/api/start", headers={"Host": "evil.example"}).status_code == 400


def test_stop_needs_sign_in_and_typed_confirmation(console):
    stop = {"action": "stop_all", "params": {}}
    ran = lambda: [m for m in console.sent if m["op"] == "run"]  # noqa: E731
    assert console.post("/api/actions", json={**stop, "confirm": "STOP"}, headers=H).status_code == 401
    assert sign_in(console, "admin", "wrong") == 401 and sign_in(console, "root", "wrong") == 401
    assert sign_in(console, "admin", "correct horse") == 200
    assert console.post("/api/actions", json=stop, headers=H).status_code == 400
    assert ran() == []
    assert console.post("/api/actions", json={**stop, "confirm": "STOP"}, headers=H).status_code == 200
    assert ran()[0]["action"] == "stop_all"


def test_public_snapshot_holds_only_named_fields(console, tmp_path):
    from sre_agent import console as c
    c.watcher.refresh()
    text = (tmp_path / "public" / "snapshot.json").read_text()
    snap = json.loads(text)
    assert snap["found"][0]["kind"] == "database_down"
    assert "verdicts" in snap and any(i["report"]["evidence"] for i in snap["incidents"]) == bool(snap["incidents"])
    for private in ("service-now", "alerts", "hours_since_backup", "disk_percent", "job", "minutes_since_release", "facts", "runner_ok"):
        assert f'"{private}"' not in text and "service-now.com" not in text


def test_public_results_hide_versions_and_program_output():
    from sre_agent.console import public_message as m
    ok = {"event": "finished", "ok": True}
    assert m({**ok, "message": "Healthy. Oracle 23.26.4.0.0, 1.9 of 12 GB used."}) == "Healthy. Oracle (version hidden), 1.9 of 12 GB used."
    assert m({**ok, "message": "Healthy. Kubernetes v1.37.4+k3s1. This is the newest."}) == "Healthy. Kubernetes (version hidden). This is the newest."
    assert m({"event": "finished", "ok": False, "message": "apt: secret path"}) == ""
    assert m({"event": "refused", "ok": None, "message": "Stop the app first."}) == "Stop the app first."


def test_visitors_cannot_act_although_they_see_the_controls(viewer):
    sign_in(viewer, "recruiter", "recruiter-readonly")
    for path in ("actions", "incidents", "incidents/1/acknowledge", "incidents/1/resolve", "refresh", "ask"):
        for method in ("post", "put", "delete", "patch"):
            assert viewer.request(method, "/api/" + path, headers=H).status_code in (404, 405)


def test_a_workaround_must_match_its_incident(console):
    from sre_agent import console as c
    c.watcher.refresh()
    c.watcher.refresh()
    i = c.watcher.view["incidents"][0]
    assert i["workaround"]["action"] == "start_database"
    sign_in(console, "admin", "correct horse")
    ask = {"params": {}, "incident": i["id"], "proposed": True}
    assert console.post("/api/actions", json={**ask, "action": "start_all"}, headers=H).status_code == 409
    assert console.post("/api/actions", json={**ask, "action": "start_database", "incident": 999}, headers=H).status_code == 409
    assert not [m for m in console.sent if m["op"] == "run"]
    assert console.post("/api/actions", json={**ask, "action": "start_database"}, headers=H).status_code == 200
    assert c.phase(c.watcher.store.get(i["id"])) in ("working", "failed")


def test_pdf_downloads(console, viewer, tmp_path):
    from sre_agent import console as c
    c.watcher.refresh()
    c.watcher.refresh()
    i = c.watcher.view["incidents"][0]["id"]
    assert console.get(f"/api/incidents/{i}/report.pdf").status_code == 401
    sign_in(console, "admin", "correct horse")
    r = console.get(f"/api/incidents/{i}/report.pdf")
    assert r.content.startswith(b"%PDF") and "INC0000001-RCA.pdf" in r.headers["content-disposition"]
    assert console.get("/api/incidents/99/report.pdf").status_code == 404
    from sre_agent import viewer as v
    v.SNAPSHOT.write_text((tmp_path / "public" / "snapshot.json").read_text())
    assert viewer.get(f"/api/incidents/{i}/report.pdf").status_code == 401
    sign_in(viewer, "demo", "demo-readonly")
    assert viewer.get(f"/api/incidents/{i}/report.pdf").content.startswith(b"%PDF")
    assert viewer.get("/api/sandbox/database_down/report.pdf").content.startswith(b"%PDF")
    assert viewer.get("/api/sandbox/healthy/report.pdf").status_code == 404


def test_logins_are_limited(viewer):
    assert [sign_in(viewer, "demo", "wrong") for _ in range(11)][-1] == 429
