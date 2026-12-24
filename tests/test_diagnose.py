import json

import anthropic
import httpx2
import pytest

from sre_agent import sandbox
from sre_agent.diagnose import REPAIRS, Claude, Diagnosis, by_rules
from sre_agent.facts import Facts
from sre_agent.store import Store


def scene(name):
    return sandbox.SCENARIOS[name][1]


@pytest.mark.parametrize("name,kind,action", [
    ("healthy", "healthy", None), ("database_down", "database_down", "start_database"), ("maintenance", "planned_stop", None),
    ("starting", "starting", None),
    ("bad_release", "bad_release", None), ("out_of_memory", "out_of_memory", "restart_app"), ("unhealthy", "app_unhealthy", "restart_app"),
    ("low_memory", "memory_low", None), ("blind", "cannot_tell", None)])
def test_rules(name, kind, action):
    found = by_rules(scene(name))
    assert [(d.kind, d.action) for d in found] == [(kind, action)]


def test_muted_app_alerts_are_reported_as_evidence():
    assert any("AppDown prod" in e for e in by_rules(scene("database_down"))[0].evidence)


def test_missing_data_is_never_called_healthy():
    assert by_rules(Facts())[0].kind == "cannot_tell"


def fake_claude(reply, stop="end_turn", status=200):
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        body = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "stop_reason": stop,
                "stop_sequence": None, "content": [{"type": "text", "text": reply}], "usage": {"input_tokens": 1, "output_tokens": 1}}
        return httpx2.Response(status, json=body)
    http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    return Claude(anthropic.Anthropic(api_key="test", max_retries=0, http_client=http)), sent


def answer(**kw):
    return json.dumps({"kind": "database_down", "env": None, "title": "t", "summary": "s", "evidence": [], "confidence": "high",
                       "action": "start_database", "replicas": None, "next_step": "n", **kw})


def test_request_shape_and_answer():
    claude, sent = fake_claude(answer())
    f = scene("database_down")
    d = claude.explain(f, by_rules(f)[0])
    assert isinstance(d, Diagnosis) and d.action == "start_database"
    body = sent[0]
    assert body["model"] == "claude-opus-5-6" and body["fallbacks"] == "default"
    assert body["output_config"]["effort"] == "medium" and body["output_config"]["format"]["type"] == "json_schema"
    assert "tools" not in body


@pytest.mark.parametrize("reply,stop,status", [
    (answer(action="delete_everything"), "end_turn", 200), ("not json", "end_turn", 200), (answer(), "refusal", 200),
    (answer(), "schema_enforcement_failed", 200), (answer(), "max_tokens", 200), (answer(), "end_turn", 500)])
def test_unusable_answers_are_dropped(reply, stop, status):
    f = scene("database_down")
    assert fake_claude(reply, stop, status)[0].explain(f, by_rules(f)[0]) is None


def test_an_incident_can_only_propose_a_repair():
    f = scene("unhealthy")
    assert "stop_all" not in REPAIRS
    assert fake_claude(answer(action="stop_all"))[0].explain(f, by_rules(f)[0]).action is None
    m = scene("maintenance")
    assert fake_claude(answer(action="start_all"))[0].explain(m, by_rules(m)[0]).action is None


def test_daily_limit(monkeypatch):
    monkeypatch.setattr("sre_agent.diagnose.DAILY_LIMIT", 1)
    claude, sent = fake_claude(answer())
    f = scene("database_down")
    assert claude.explain(f, by_rules(f)[0]) and claude.explain(f, by_rules(f)[0]) is None and len(sent) == 1


def test_incident_opens_once_and_closes(tmp_path):
    s = Store(tmp_path / "a.db")
    bad, good, blind = by_rules(scene("unhealthy")), by_rules(scene("healthy")), by_rules(scene("blind"))
    assert s.update(bad) == [] and len(s.update(bad)) == 1 and s.update(bad) == []
    s.update(blind)
    s.update(good)
    assert s.latest()[-1]["resolved"] is None
    s.update(good)
    assert s.latest()[-1]["resolved"]


def test_starting_opens_nothing_and_closes_nothing(tmp_path):
    s = Store(tmp_path / "a.db")
    starting, down = by_rules(scene("starting")), by_rules(scene("database_down"))
    for _ in range(4):
        assert s.update(starting) == []
    s.update(down)
    assert len(s.update(down)) == 1
    for _ in range(4):
        s.update(starting)
    assert s.latest()[0]["resolved"] is None


@pytest.mark.parametrize("metric,starting,expected", [(0, True, True), (0, False, False), (1, True, False), (None, True, True)])
def test_monitoring_wins_as_soon_as_it_sees_the_database(monkeypatch, metric, starting, expected):
    from sre_agent import facts
    monkeypatch.setattr(facts, "_get", lambda url: [])
    monkeypatch.setattr(facts, "_value", lambda q: metric if q == "oracledb_up" else None)
    assert facts.collect(False, {"database": {"starting": starting}}).database_starting is expected
