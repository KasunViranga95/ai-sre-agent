"""The safety gate: the only actions that exist, and the rules each must pass.

Pure functions, standard library only. The privileged runner imports this file and is the one place
where its answer counts. The console and the public sandbox use it only to show what would happen.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

ENVS = ("prod", "dev")
NORMAL_REPLICAS = {"prod": 2, "dev": 1}
MB_PER_COPY = 400          # measured at about 350 MB each
MEMORY_RESERVE_MB = 512
MAX_ACTIONS_PER_HOUR = 12
VERSION = re.compile(r"v\d{1,3}\.\d{1,3}\.\d{1,3}")


@dataclass(frozen=True)
class Action:
    name: str
    title: str
    effect: str
    params: dict = field(default_factory=dict)   # name -> allowed values, or a compiled pattern
    causes_outage: bool = False
    per_hour: int = 4


_ENV = {"env": ENVS}
ACTIONS = {a.name: a for a in (
    Action("start_app", "Start application", "Starts the normal number of copies.", _ENV),
    Action("stop_app", "Stop application", "Takes this environment offline.", _ENV, True),
    Action("restart_app", "Restart application", "Replaces copies one at a time.", _ENV),
    Action("scale_app", "Scale production", "Changes the number of production copies.", {"replicas": (1, 2, 3)}),
    Action("start_database", "Start database", "Starts Oracle, shared by production and dev. Restarts its service if that is stuck."),
    Action("stop_database", "Stop database", "Shuts Oracle down cleanly. The app must be stopped first.", {}, True),
    Action("start_all", "Start everything", "Database, then production, dev and the backup timer."),
    Action("stop_all", "Stop everything", "Backup timer, both app environments, then the database.", {}, True),
    Action("backup_now", "Back up now", "Exports the production and dev databases."),
    Action("restart_database", "Restart database", "Stops the app, restarts Oracle, then brings back the same copies. Offline for a few minutes.", {}, True, 2),
    Action("check_database", "Check database health", "Reads size, free space, broken objects and blocked sessions. Changes nothing."),
    Action("tune_database", "Tune database", "Refreshes this database's statistics and recompiles broken objects. Data stays as it is.", _ENV, False, 2),
    Action("test_backup", "Test a backup", "Restores the newest backup into a temporary area in dev, checks it, then removes that copy.", _ENV, False, 2),
    Action("prepare_database_upgrade", "Prepare a database upgrade",
           "Checks health and disk space, backs up, and proves that both backups restore. A person then installs the new Oracle release.", {}, False, 2),
    Action("check_kubernetes", "Check Kubernetes", "Reads the state of the server and its containers, and looks for a newer version. Changes nothing."),
    Action("upgrade_kubernetes", "Upgrade Kubernetes",
           "Installs the newest stable version, one step at a time. Saves the old one first and puts it back if anything fails. The app normally keeps running.",
           {}, True, 1),
    Action("clean_database_logs", "Clean database logs", "Removes Oracle's diagnostic files older than 14 days. No data and no backups.", {}, False, 2),
    Action("update_system", "Patch the server", "Backs up the databases, then installs Ubuntu updates. Leaves Oracle, Docker, Kubernetes and the kernel alone.", {}, False, 1),
    Action("update_app", "Release a version", "Releases a version that already passed dev.", {"version": VERSION}, False, 2),
    Action("update_tools", "Update monitoring tools", "Updates the Grafana and ntfy packages only.", {}, False, 2),
    Action("maintenance_on", "Maintenance on", "The agent stops proposing actions."),
    Action("maintenance_off", "Maintenance off", "The agent proposes actions again."),
)}
MAINTENANCE = ("maintenance_on", "maintenance_off")

# For the documentation and the UI. These have no code behind them, so no approval can enable them.
NEVER = ("Run free-form shell or SQL", "Delete or overwrite data", "Restore over production", "Delete backups",
         "Change users, grants or passwords", "Change the firewall, VPN or SSH", "Change this policy")


@dataclass
class State:
    """What the gate needs to know. The runner measures this itself; it never trusts a caller's claim."""
    kill_switch: bool = False
    maintenance: bool = False
    database_up: bool = True
    replicas: dict = field(default_factory=lambda: dict(NORMAL_REPLICAS))
    free_memory_mb: int = 3000
    backup_running: bool = False
    deploy_running: bool = False
    action_running: bool = False
    can_release: bool = True
    recent: list = field(default_factory=list)   # names of actions started in the last hour


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    reason: str


def check_params(action: Action, params) -> str | None:
    if not isinstance(params, dict) or set(params) != set(action.params):
        return f"Expected exactly these parameters: {', '.join(action.params) or 'none'}."
    for key, allowed in action.params.items():
        value = params[key]
        if isinstance(allowed, re.Pattern):
            ok = isinstance(value, str) and allowed.fullmatch(value) is not None
        else:
            ok = any(type(value) is type(a) and value == a for a in allowed)   # True must not pass as 1
        if not ok:
            return f"This value is not allowed for '{key}'."
    return None


def evaluate(name, params, s: State) -> Verdict:
    """Decide on one action. The first rule that fails is the reason given."""
    def no(reason):
        return Verdict(False, reason)

    action = ACTIONS.get(name) if isinstance(name, str) else None
    if action is None:
        return no("This action is not on the allowed list.")
    problem = check_params(action, params)
    if problem:
        return no(problem)
    if s.kill_switch:
        return no("The kill switch is on. Nothing can run.")
    if name in MAINTENANCE:
        return Verdict(True, "Allowed.")
    if s.action_running:
        return no("Another action is still running.")
    if s.backup_running:
        return no("A database backup is running.")
    if s.deploy_running:
        return no("A release is in progress.")
    if s.recent.count(name) >= action.per_hour:
        return no(f"Limit reached: {action.per_hour} an hour for this action.")
    if len(s.recent) >= MAX_ACTIONS_PER_HOUR:
        return no(f"Limit reached: {MAX_ACTIONS_PER_HOUR} actions an hour in total.")

    needs_db = ("start_app", "restart_app", "scale_app", "backup_now", "update_app", "restart_database", "check_database",
                "tune_database", "test_backup", "prepare_database_upgrade", "update_system")
    if name in needs_db and not s.database_up:
        return no("The database is down. Start it first.")

    env = params.get("env")
    running = s.replicas.get(env or "prod", 0)
    extra_copies = 0
    if name == "start_app":
        if running:
            return no("This environment is already running.")
        extra_copies = NORMAL_REPLICAS[env]
    elif name in ("stop_app", "restart_app") and not running:
        return no("This environment is not running.")
    elif name == "restart_app":
        extra_copies = 1          # a rolling restart runs one extra copy for a moment
    elif name == "scale_app":
        if not running:
            return no("Production is not running.")
        if params["replicas"] == running:
            return no("Production already has that many copies.")
        extra_copies = max(0, params["replicas"] - running)
    elif name == "start_database" and s.database_up:
        return no("The database is already running.")
    elif name == "stop_database":
        if not s.database_up:
            return no("The database is already stopped.")
        if any(s.replicas.values()):
            return no("The application is still running. Stop it first.")
    elif name == "start_all" and s.database_up and all(s.replicas.get(e) for e in ENVS):
        return no("Everything is already running.")
    elif name == "stop_all" and not s.database_up and not any(s.replicas.values()):
        return no("Everything is already stopped.")
    elif name == "update_app" and not s.can_release:
        return no("Releases are not set up: no GitHub token on the server.")

    if extra_copies and s.free_memory_mb < extra_copies * MB_PER_COPY + MEMORY_RESERVE_MB:
        return no(f"Not enough free memory for {extra_copies} more {'copy' if extra_copies == 1 else 'copies'}.")
    return Verdict(True, "Allowed.")
