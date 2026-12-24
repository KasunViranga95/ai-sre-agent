"""Workarounds, the incident timeline, and the report with its root cause."""
import json
import sqlite3

import pytest

from sre_agent import console, policy, report, sandbox
from sre_agent.diagnose import REPAIRS, by_rules
from sre_agent.store import Store


def facts(name, **changes):
    return sandbox.SCENARIOS[name][1].model_copy(update=changes)


def make(tmp_path, f):
    s = Store(tmp_path / "a.db")
    s.update(by_rules(f), now=1000, facts=f.model_dump_json())
    s.update(by_rules(f), now=1030, facts=f.model_dump_json())
    return s


@pytest.mark.parametrize("name", sandbox.SCENARIOS)
def test_every_problem_has_a_workaround_and_a_report(name):
    for d in by_rules(facts(name)):
        if d.kind in ("healthy", "planned_stop", "starting"):
            continue
        plan = report.workaround(d.model_dump())
        assert plan["steps"] and plan["text"]
        if plan["action"]:
            assert plan["action"] in REPAIRS
            assert policy.check_params(policy.ACTIONS[plan["action"]], plan["params"]) is None
            assert not policy.ACTIONS[plan["action"]].causes_outage
        assert report.PLAYBOOK[d.kind][0]


@pytest.mark.parametrize("changes,words", [
    ({"database_service": "inactive"}, "normal stop command"), ({"database_service": "active"}, "points to a crash"),
    ({"database_service": "failed"}, "failed to start"), ({"server_minutes_up": 5}, "server restarted"), ({}, "stopped answering")])
def test_database_root_cause_follows_the_facts(tmp_path, changes, words):
    f = facts("database_down", **changes)
    r = report.build(make(tmp_path, f).latest()[0])
    assert words in r["cause"] and r["unknown"]


def test_monitoring_fault_is_not_called_an_outage():
    d = by_rules(facts("healthy", database_up=False, database_listening=True))[0]
    assert d.kind == "database_unclear" and d.action is None


def test_timeline_from_problem_to_recovery(tmp_path):
    s = make(tmp_path, facts("unhealthy"))
    i = s.latest()[0]["id"]
    assert console.phase(s.get(i)) == "open"
    s.event(i, "started", "admin started it", "An operator started it")
    assert console.phase(s.get(i)) == "working"
    s.event(i, "done", "finished")
    assert console.phase(s.get(i)) == "checking"
    for _ in range(2):
        s.update(by_rules(facts("healthy")))
    done = console.describe(s.get(i))
    assert done["phase"] == "resolved" and [e["kind"] for e in done["report"]["timeline"]] == ["opened", "started", "done", "resolved"]
    assert "confirmed recovery" in done["report"]["fix"]
    assert "admin" in json.dumps(done["report"]) and "admin" not in json.dumps(done["public_report"])
    assert done["report"]["evidence"] and not done["public_report"]["evidence"]


def test_a_workaround_that_does_not_help_is_reported(tmp_path):
    f = facts("unhealthy")
    s = make(tmp_path, f)
    i = s.latest()[0]["id"]
    s.event(i, "done", "finished")
    s.update(by_rules(f))
    assert console.phase(s.get(i)) == "checking"
    import time
    s.update(by_rules(f), now=time.time() + 700)
    assert console.phase(s.get(i)) == "failed"


def test_history_from_the_first_version_still_opens(tmp_path):
    db = sqlite3.connect(tmp_path / "a.db")
    db.execute("create table incidents(id integer primary key, key text, opened real, resolved real, rule text, ai text)")
    db.execute("insert into incidents values(1,'database_down:',1,2,?,null)", (by_rules(facts("database_down"))[0].model_dump_json(),))
    db.commit()
    db.close()
    old = console.describe(Store(tmp_path / "a.db").latest()[0])
    assert old["phase"] == "resolved" and old["report"]["cause"]
    assert len(old["report"]["timeline"]) == 2 and old["report"]["fix"].startswith("Not recorded")
