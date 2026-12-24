import pytest

from sre_agent.policy import ACTIONS, ENVS, State, evaluate

OFF = {"prod": 0, "dev": 0}


def ok(name, params=None, **state):
    return evaluate(name, params or {}, State(**state)).allowed


@pytest.mark.parametrize("name", ["rm -rf /", "drop_table", "", None, 7, ["stop_all"], "stop_all; reboot", "STOP_ALL"])
def test_unlisted_actions_are_refused(name):
    assert not ok(name)


@pytest.mark.parametrize("params", [
    {}, {"env": "PROD"}, {"env": "prod; rm -rf /"}, {"env": "prod", "extra": 1}, {"env": ["prod"]}, {"env": None}, [], None, "prod"])
def test_bad_parameters_are_refused(params):
    assert not evaluate("restart_app", params, State()).allowed


@pytest.mark.parametrize("n", [0, 4, 50, -1, "2", True, 1.0, None])
def test_production_stays_between_1_and_3_copies(n):
    assert not ok("scale_app", {"replicas": n})


@pytest.mark.parametrize("v", ["main", "v1.2", "v1.2.3\n", "v1.2.3 --force", "../v1.2.3", "v1.2.3;id"])
def test_only_release_versions_are_accepted(v):
    assert not ok("update_app", {"version": v})
    assert ok("update_app", {"version": "v1.2.3"})


def test_kill_switch_stops_everything():
    values = {"env": "prod", "replicas": 1, "version": "v1.0.0"}
    for a in ACTIONS.values():
        v = evaluate(a.name, {k: values[k] for k in a.params}, State(kill_switch=True))
        assert not v.allowed and "kill switch" in v.reason


@pytest.mark.parametrize("busy", ["backup_running", "deploy_running", "action_running"])
def test_never_during_other_work(busy):
    assert not ok("restart_app", {"env": "prod"}, **{busy: True})


def test_database_never_stops_under_a_running_app():
    assert not ok("stop_database")
    assert not ok("stop_database", replicas={"prod": 0, "dev": 1})
    assert ok("stop_database", replicas=OFF)


@pytest.mark.parametrize("env", ENVS)
def test_app_needs_the_database(env):
    assert not ok("start_app", {"env": env}, replicas=OFF, database_up=False)
    assert ok("start_app", {"env": env}, replicas=OFF)


def test_memory_is_checked_before_adding_copies():
    assert not ok("scale_app", {"replicas": 3}, free_memory_mb=800)
    assert ok("scale_app", {"replicas": 1}, free_memory_mb=800)


def test_limits():
    assert not ok("restart_app", {"env": "dev"}, recent=["restart_app"] * 4)
    assert not ok("restart_app", {"env": "dev"}, recent=["backup_now"] * 12)


def test_release_needs_a_token():
    assert not ok("update_app", {"version": "v1.2.3"}, can_release=False)
