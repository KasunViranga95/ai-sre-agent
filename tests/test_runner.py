"""The runner with every system command replaced by a recorder."""
import importlib.util
import pathlib
import time

import pytest

from sre_agent import policy


@pytest.fixture
def r(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("sre_runner", pathlib.Path(__file__).parent.parent / "runner/sre_runner.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.AUDIT, m.MAINTENANCE = tmp_path / "audit.jsonl", tmp_path / "maintenance"
    m.world = {"db": True, "prod": 2, "dev": 1}
    m.calls = []

    def run(*argv, **_):
        m.calls.append(argv)
        line = " ".join(argv)
        if "scale" in argv:
            m.world["dev" if "tasks-dev" in argv else "prod"] = int(argv[-1].split("=")[1])
        if m.DB_UNIT in line:
            m.world["db"] = "start" in argv
        return '{"app":"x"}' if "matchLabels" in line else ""
    monkeypatch.setattr(m, "run", run)
    monkeypatch.setattr(m, "database_up", lambda: m.world["db"])
    monkeypatch.setattr(m, "replicas", lambda env: m.world[env])
    monkeypatch.setattr(m, "measure", lambda: policy.State(
        database_up=m.world["db"], replicas={e: m.world[e] for e in policy.ENVS}, action_running=m._job["running"],
        recent=[x["action"] for x in m.audit_rows() if x["event"] == "started"]))
    return m


def do(r, name, **params):
    reply = r.handle({"op": "run", "action": name, "params": params, "by": "operator"})
    for _ in range(200):
        if not r._job["running"]:
            break
        time.sleep(0.01)
    return reply


def test_stop_and_start_everything_in_the_right_order(r):
    assert do(r, "stop_all")["ok"] and r._job["ok"]
    changes = [c for c in r.calls if "scale" in c or (c[0] == "systemctl" and c[1] != "is-active")]
    assert changes[0] == ("systemctl", "stop", "erp-backup.timer")
    assert changes[-1] == ("systemctl", "stop", "oracle-free.service")
    assert r.world == {"db": False, "prod": 0, "dev": 0} and r.MAINTENANCE.exists()
    r.calls.clear()
    assert do(r, "start_all")["ok"] and r._job["ok"]
    changes = [c for c in r.calls if "scale" in c or (c[0] == "systemctl" and c[1] != "is-active")]
    assert changes[0] == ("systemctl", "start", "oracle-free.service")
    assert changes[-1] == ("systemctl", "start", "erp-backup.timer")
    assert r.world == {"db": True, "prod": 2, "dev": 1} and not r.MAINTENANCE.exists()


def test_refusals_run_nothing_and_are_recorded(r):
    for name, params in (("stop_database", {}), ("rm -rf /", {}), ("restart_app", {"env": "x; id"})):
        assert not do(r, name, **params)["ok"]
    assert r.calls == [] and [x["event"] for x in r.audit_rows()] == ["refused"] * 3
    assert "rm -rf" not in r.AUDIT.read_text()


def test_failure_is_reported(r, monkeypatch):
    def broken(**_):
        raise r.StepFailed("no")
    monkeypatch.setitem(r.STEPS, "restart_app", broken)
    assert do(r, "restart_app", env="dev")["ok"]
    assert r._job["ok"] is False and r.audit_rows()[-1]["message"] == "no"


def test_unknown_requests(r):
    assert not r.handle({"op": "shell", "cmd": "id"})["ok"]


@pytest.mark.parametrize("unit,port,age,expected", [
    ("activating", False, 0, True), ("active", True, 60, True), ("active", True, 3600, False),
    ("active", False, 60, False), ("inactive", False, 60, False), ("failed", False, 60, False)])
def test_starting_ends_by_itself(r, monkeypatch, unit, port, age, expected):
    monkeypatch.setattr(r, "unit_state", lambda _: unit)
    monkeypatch.setattr(r, "database_up", lambda: port)
    monkeypatch.setattr(r.time, "monotonic", lambda: 10_000)
    monkeypatch.setattr(r, "run", lambda *a, **k: f"{(10_000 - age) * 1_000_000}\n")
    assert r.database_starting() is expected


@pytest.mark.parametrize("unit,verb", [("active", "restart"), ("inactive", "start"), ("failed", "start")])
def test_a_crashed_database_is_restarted(r, monkeypatch, unit, verb):
    """After a crash systemd still says active, and a plain start would do nothing."""
    r.world["db"] = False
    monkeypatch.setattr(r, "unit_state", lambda _: unit)
    monkeypatch.setattr(r, "run", lambda *a, **_: r.calls.append(a) or r.world.update(db=True) or "")
    r.start_database()
    assert r.calls == [("systemctl", verb, r.DB_UNIT)]
