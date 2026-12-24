"""The ServiceNow link and the PDF, against a stand-in ServiceNow."""
import io
import json
import urllib.error
import urllib.parse

import pypdf
import pytest

from sre_agent import console, pdf, report, sandbox, servicenow
from sre_agent.diagnose import by_rules
from sre_agent.store import Store

ENV = {"SERVICENOW_INSTANCE": "https://dev12345.service-now.com", "SERVICENOW_USER": "u", "SERVICENOW_PASSWORD": "p"}


class Fake:
    """Keeps tables like ServiceNow does. fail: HTTP codes to answer first."""

    def __init__(self, fail=(), closes=True):
        self.tables, self.files, self.events, self.fail, self.closes, self.requests = {"incident": [], "problem": []}, [], [], list(fail), closes, []

    def open(self, req, timeout):
        self.requests.append(req)
        url = urllib.parse.urlparse(req.full_url)
        query = dict(urllib.parse.parse_qsl(url.query))
        if self.fail:
            raise urllib.error.HTTPError(req.full_url, self.fail.pop(0), "no", {}, None)
        if url.path.endswith("/attachment/file"):
            self.files.append((query, req.data, req.headers["Content-type"]))
            result = {}
        elif url.path.endswith("jsonv2"):
            self.events += json.loads(req.data)["records"]
            result = {}
        else:
            parts = url.path.split("/")
            table = self.tables[parts[4]]
            if req.method == "GET":
                result = [r for r in table if "correlation_id=" + r["correlation_id"] == query["sysparm_query"]]
            elif req.method == "POST":
                result = {"sys_id": f"{len(table) + 1:032x}", "number": f"X{len(table) + 1}", "state": "1", "notes": [], **json.loads(req.data)}
                table.append(result)
            else:
                result = next(r for r in table if r["sys_id"] == parts[5])
                change = json.loads(req.data)
                if not self.closes:
                    change.pop("state", None)
                if "work_notes" in change:
                    result["notes"].append(change.pop("work_notes"))
                result.update(change)
        return io.BytesIO(json.dumps({"result": result}).encode())


def store_with(tmp_path, name="unhealthy"):
    s = Store(tmp_path / "a.db")
    s.to_sync()
    for _ in range(2):
        s.update(by_rules(sandbox.SCENARIOS[name][1]), facts=sandbox.SCENARIOS[name][1].model_dump_json())
    return s


def go(link, s):
    link.retry_at, link.stuck = 0, {}
    waiting = s.to_sync()
    link.run([console.describe(i) for i in waiting], {i["id"]: i["sn"] for i in waiting}, s.save_sync)


def finish(s):
    s.event(1, "started", "admin started it")
    s.event(1, "done", "finished")
    for _ in range(2):
        s.update(by_rules(sandbox.SCENARIOS["healthy"][1]))


def test_life_of_a_ticket(tmp_path):
    fake, s = Fake(), store_with(tmp_path)
    link = servicenow.ServiceNow({**ENV, "SERVICENOW_EVENTS": "1"}, fake)
    go(link, s)
    inc, prb = fake.tables["incident"][0], fake.tables["problem"][0]
    assert inc["problem_id"] == prb["sys_id"] and inc["state"] == "1" and len(inc["notes"]) == 1 and link.error == ""
    shown = console.describe(s.get(1))["servicenow"]
    assert {k: v["number"] for k, v in shown.items()} == {"incident": "X1", "problem": "X1"}
    assert shown["incident"]["url"] == f"https://dev12345.service-now.com/incident.do?sys_id={inc['sys_id']}"
    assert shown["problem"]["url"] == f"https://dev12345.service-now.com/problem.do?sys_id={prb['sys_id']}"
    finish(s)
    go(link, s)
    assert inc["state"] == "6" and inc["close_code"] == "Solution provided" and "Root cause" in inc["close_notes"] and prb["cause_notes"]
    query, data, kind = fake.files[0]
    assert data.startswith(b"%PDF") and kind == "application/pdf" and query["table_sys_id"] == prb["sys_id"]
    assert [e["severity"] for e in fake.events] == ["4", "0"] and s.to_sync() == []
    before = len(fake.requests)
    go(link, s)
    assert len(fake.requests) == before


def test_it_continues_after_errors_without_duplicates(tmp_path):
    fake, s = Fake(fail=[503]), store_with(tmp_path)
    link = servicenow.ServiceNow(ENV, fake)
    go(link, s)
    assert "503" in link.error and link.retry_at > 0
    fake.fail = []
    go(link, s)
    s.save_sync(1, {})                       # as if the answer had been lost
    go(link, s)
    assert len(fake.tables["incident"]) == len(fake.tables["problem"]) == 1 and link.error == ""


def test_a_ticket_that_does_not_close_is_reported(tmp_path):
    fake, s = Fake(closes=False), store_with(tmp_path)
    finish(s)
    link = servicenow.ServiceNow(ENV, fake)
    go(link, s)
    assert "SERVICENOW_CLOSE_CODE" in link.error and s.to_sync()


@pytest.mark.parametrize("instance", ["http://dev1.service-now.com", "https://evil.example", "https://dev1.service-now.com.evil.example",
                                      "https://dev1.service-now.com/x", "https://u@dev1.service-now.com"])
def test_credentials_only_go_to_servicenow(instance):
    link = servicenow.ServiceNow({**ENV, "SERVICENOW_INSTANCE": instance})
    assert not link.enabled and link.problem


def test_off_without_settings_and_never_shows_secrets():
    assert not servicenow.ServiceNow({}).enabled
    link = servicenow.ServiceNow({"SERVICENOW_INSTANCE": ENV["SERVICENOW_INSTANCE"], "SERVICENOW_API_KEY": "top-secret"})
    assert link.enabled and "top-secret" not in json.dumps(link.status())


def test_incidents_closed_before_the_link_stay_out(tmp_path):
    s = Store(tmp_path / "a.db")
    for n in ("unhealthy", "unhealthy", "healthy", "healthy"):
        s.update(by_rules(sandbox.SCENARIOS[n][1]), now=1000)
    assert s.to_sync() == []


def text_of(data):
    return " ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages)


@pytest.mark.parametrize("scene", [s for s in sandbox.listing() if s["example"]], ids=lambda s: s["id"])
def test_every_simulated_problem_makes_a_pdf(scene):
    text = text_of(pdf.build(scene["example"]["report"]))
    for part in ("SIMULATION", "Executive summary", "Timeline", "Root cause", "Corrective and preventive actions", "Review and approval"):
        assert part in text


def test_the_pdf_survives_odd_text_and_hides_names_in_public(tmp_path):
    s = store_with(tmp_path)
    s.event(1, "started", "admin <b>&\u4e2d\u6587 started it", "An operator started it")
    s.add_evidence(1, [{"time": 5.0, "source": "Server log", "code": "manual_app", "user": "ubuntu", "text": "User 'ubuntu' changed the number of copies"}])
    private, public = text_of(pdf.build(report.build(s.get(1)))), text_of(pdf.build(report.build(s.get(1), public=True)))
    assert "DRAFT" in private and "admin <b>&" in private and "ubuntu" in private
    assert "admin <b>" not in public and "An operator started it" in public and "ubuntu" not in public


def test_who_stopped_it_reaches_the_root_cause(tmp_path):
    f = sandbox.SCENARIOS["healthy"][1].model_copy(deep=True)
    f.dev.wanted, f.dev.healthy = 0, False
    s = Store(tmp_path / "a.db")
    for _ in range(2):
        s.update(by_rules(f), now=1065, facts=f.model_dump_json())
    s.add_evidence(1, [{"time": 1000.0, "source": "Server log", "code": "manual_app", "user": "ubuntu", "text": "x"}])
    r, public = report.build(s.get(1)), report.build(s.get(1), public=True)
    assert "User 'ubuntu'" in r["cause"] and r["metrics"]["detect"] == 65 and r["timeline"][0]["kind"] == "evidence"
    assert "A person" in public["cause"] and "ubuntu" not in json.dumps(public)


def answers(monkeypatch, link, choices):
    def call(method, path, query=None, **_):
        assert method == "GET"
        if path.endswith("sys_choice"):
            if choices is None:
                raise servicenow.SyncError("403")
            return [{"value": c} for c in choices]
        return []
    monkeypatch.setattr(link, "_call", call)


@pytest.mark.parametrize("choices,expected", [(["Solution provided"], "exists"), (["Solved (Permanently)"], "WARNING"), (None, "Could not read")])
def test_the_login_check_only_reads_and_explains(monkeypatch, choices, expected):
    link = servicenow.ServiceNow(ENV)
    answers(monkeypatch, link, choices)
    assert expected in link.check()[-1]


def test_an_address_that_cannot_be_reached_is_explained():
    class Down:
        def open(self, *_, **__):
            raise urllib.error.URLError("no such host")
    with pytest.raises(servicenow.SyncError, match="Cannot reach https://dev12345"):
        servicenow.ServiceNow(ENV, Down()).check()


@pytest.fixture
def watcher(tmp_path, monkeypatch):
    """A console whose database goes down, connected to the stand-in."""
    monkeypatch.setattr(console, "DATA", tmp_path)
    monkeypatch.setattr(console, "runner", lambda **_: {"ok": True, "state": {}, "job": {}, "history": []})
    monkeypatch.setattr(console, "collect", lambda *_: sandbox.SCENARIOS["database_down"][1])
    monkeypatch.setattr(console, "trends", dict)
    w = console.Watcher(Store(tmp_path / "a.db"), type("NoClaude", (), {"enabled": False, "explain": lambda *_: None})(), servicenow.ServiceNow(ENV, Fake()))
    w.store.to_sync()
    return w


def test_servicenow_gets_an_alert_before_the_agent_shows_it(watcher):
    seen, real = [], watcher.servicenow.opener.open

    def spy(req, timeout):
        seen.append(len(watcher.view.get("incidents", [])))
        return real(req, timeout)
    watcher.servicenow.opener.open = spy
    watcher.refresh()
    assert not seen                                     # one failed check is not an alert yet
    watcher.refresh()
    assert seen and set(seen) == {0}                    # nothing was on the agent's page while ServiceNow got it
    assert watcher.view["incidents"][0]["servicenow"]["incident"]["number"] == "X1"


def test_a_slow_servicenow_never_hides_an_alert(watcher, monkeypatch):
    import threading
    import time
    monkeypatch.setattr(console, "SERVICENOW_FIRST", .2)
    answer, real = threading.Event(), watcher.servicenow.opener.open
    watcher.servicenow.opener.open = lambda req, timeout: answer.wait(5) and real(req, timeout)
    watcher.refresh()
    start = time.time()
    watcher.refresh()
    assert time.time() - start < 2 and watcher.view["incidents"][0]["servicenow"] == {}
    answer.set()                                        # the background sync goes on; a second one must not repeat it
    watcher.sync_tickets()
    fake = real.__self__
    assert len(fake.tables["incident"]) == 1 and len(fake.tables["incident"][0]["notes"]) == 1


def test_an_unreachable_servicenow_does_not_delay_the_next_alert(watcher):
    calls = []

    def down(req, timeout):
        calls.append(1)
        raise urllib.error.URLError("asleep")
    watcher.servicenow.opener.open = down
    watcher.refresh()
    watcher.refresh()
    assert watcher.view["incidents"] and "Cannot reach" in watcher.view["servicenow"]["error"] and len(calls) == 1
    watcher.servicenow_first()
    assert len(calls) == 1                              # it waits before trying again


def test_one_bad_ticket_does_not_hold_up_a_new_alert(tmp_path):
    fake, s = Fake(closes=False), store_with(tmp_path)
    finish(s)
    link = servicenow.ServiceNow(ENV, fake)
    go(link, s)
    for _ in range(2):
        s.update(by_rules(sandbox.SCENARIOS["database_down"][1]))
    waiting = s.to_sync()
    link.run([console.describe(i) for i in waiting], {i["id"]: i["sn"] for i in waiting}, s.save_sync)      # no waiting time reset
    assert [t["short_description"] for t in fake.tables["incident"]][-1] == "The database is down"
    assert "INC0000001" in link.error and "SERVICENOW_CLOSE_CODE" in link.error
