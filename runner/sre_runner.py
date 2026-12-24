#!/usr/bin/python3 -I
"""Privileged runner: the only part that can change the server.

Runs as root on the host and listens on a Unix socket. It accepts an action NAME, measures the real state
itself, asks the policy, and runs fixed commands. It never runs text it was given. Standard library only.
"""
import json
import os
import pathlib
import pwd
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, "/opt/sre-runner")
from sre_agent import policy  # noqa: E402

SOCKET = "/run/sre-runner/runner.sock"
STATE_DIR = pathlib.Path("/var/lib/sre-runner")
AUDIT = STATE_DIR / "audit.jsonl"
MAINTENANCE = STATE_DIR / "maintenance"
KILL_SWITCH = pathlib.Path("/etc/sre-agent/disabled")
GITHUB_TOKEN = pathlib.Path("/etc/sre-agent/github-token")
RELEASE_REPO = os.environ.get("RELEASE_REPO", "")
RELEASE_WORKFLOW = os.environ.get("RELEASE_WORKFLOW", "promote.yml")
AGENT_USER = os.environ.get("AGENT_USER", "sre-agent")

DEPLOYMENT = os.environ.get("APP_DEPLOYMENT", "tasks-app")
NAMESPACE = {"prod": os.environ.get("NS_PROD", "tasks"), "dev": os.environ.get("NS_DEV", "tasks-dev")}
DB_UNIT = os.environ.get("DB_UNIT", "oracle-free.service")
STARTING_SECONDS = 420
DB_PORT = int(os.environ.get("DB_PORT", "1539"))
BACKUP = os.environ.get("BACKUP_UNIT", "erp-backup")
TOOL_PACKAGES = ("grafana", "ntfy")
KUBECTL = ("/usr/local/bin/k3s", "kubectl")

_lock = threading.Lock()
_job = {"id": 0, "running": False}


class StepFailed(Exception):
    pass


def run(*argv, timeout=60, check=True):
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive",
                            "KUBECONFIG": "/etc/rancher/k3s/k3s.yaml"})
    if check and p.returncode:
        raise StepFailed(f"{os.path.basename(argv[0])} failed: {(p.stderr or p.stdout).strip()[-300:]}")
    return p.stdout.strip()


# ------------------------------------------------------------------ measuring

def unit_state(unit):
    return run("systemctl", "is-active", unit, check=False)


def database_up():
    if unit_state(DB_UNIT) != "active":
        return False
    try:
        socket.create_connection(("127.0.0.1", DB_PORT), timeout=2).close()
        return True
    except OSError:
        return False


def database_starting():
    """True while it starts, and for a few minutes after: the monitoring tool retries a lost database only every 5 minutes."""
    state = unit_state(DB_UNIT)
    if state == "activating":
        return True
    if state != "active" or not database_up():
        return False
    since = run("systemctl", "show", DB_UNIT, "-p", "ActiveEnterTimestampMonotonic", "--value").strip()
    return since.isdigit() and time.monotonic() - int(since) / 1e6 < STARTING_SECONDS


def replicas(env):
    return int(run(*KUBECTL, "-n", NAMESPACE[env], "get", "deploy", DEPLOYMENT, "-o", "jsonpath={.spec.replicas}") or 0)


def free_memory_mb():
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) // 1024
    return 0


def audit_rows():
    try:
        return [json.loads(x) for x in AUDIT.read_text().splitlines()[-200:]]
    except FileNotFoundError:
        return []


def measure():
    hour_ago = time.time() - 3600
    return policy.State(
        kill_switch=KILL_SWITCH.exists(),
        maintenance=MAINTENANCE.exists(),
        database_up=database_up(),
        replicas={e: replicas(e) for e in policy.ENVS},
        free_memory_mb=free_memory_mb(),
        backup_running=unit_state(BACKUP + ".service") in ("active", "activating"),
        deploy_running=subprocess.run(["pgrep", "-f", "Runner.Worker"], capture_output=True).returncode == 0,
        action_running=_job["running"],
        can_release=bool(RELEASE_REPO) and GITHUB_TOKEN.exists(),
        recent=[r["action"] for r in audit_rows() if r["event"] == "started" and r["time"] > hour_ago],
    )


# ------------------------------------------------------------------ steps

def scale(env, n):
    run(*KUBECTL, "-n", NAMESPACE[env], "scale", f"deployment/{DEPLOYMENT}", f"--replicas={n}")


def wait_ready(env):
    run(*KUBECTL, "-n", NAMESPACE[env], "rollout", "status", f"deployment/{DEPLOYMENT}", "--timeout=300s", timeout=320)


def wait_gone(env):
    """Wait until no copy is left, so that the database is never stopped under a running app."""
    selector = json.loads(run(*KUBECTL, "-n", NAMESPACE[env], "get", "deploy", DEPLOYMENT,
                              "-o", "jsonpath={.spec.selector.matchLabels}"))
    labels = ",".join(f"{k}={v}" for k, v in selector.items())
    for _ in range(60):
        names = run(*KUBECTL, "-n", NAMESPACE[env], "get", "pods", "-l", labels, "--no-headers",
                    "--field-selector=status.phase!=Succeeded,status.phase!=Failed").splitlines()
        if not [n for n in names if n.startswith(DEPLOYMENT)]:
            return
        time.sleep(2)
    raise StepFailed(f"{env} copies did not stop in 2 minutes")


def start_app(env):
    scale(env, policy.NORMAL_REPLICAS[env])
    wait_ready(env)


def stop_app(env):
    scale(env, 0)
    wait_gone(env)


def restart_app(env):
    run(*KUBECTL, "-n", NAMESPACE[env], "rollout", "restart", f"deployment/{DEPLOYMENT}")
    wait_ready(env)


def scale_app(replicas):
    scale("prod", replicas)
    wait_ready("prod")


def start_database():
    # After a crash the service still counts as active, and a plain start would do nothing.
    stuck = unit_state(DB_UNIT) == "active" and not database_up()
    run("systemctl", "restart" if stuck else "start", DB_UNIT, timeout=920)
    for _ in range(30):
        if database_up():
            return
        time.sleep(2)
    raise StepFailed("the database listener did not answer in 1 minute")


def stop_database():
    run("systemctl", "stop", BACKUP + ".timer")     # the backup unit would start the database again
    run("systemctl", "stop", DB_UNIT, timeout=320)


def start_all():
    if not database_up():
        start_database()
    for env in policy.ENVS:
        if not replicas(env):
            start_app(env)
    run("systemctl", "start", BACKUP + ".timer")    # last: a missed backup may start straight away


def stop_all():
    run("systemctl", "stop", BACKUP + ".timer")
    for env in policy.ENVS:
        if replicas(env):
            stop_app(env)
    if database_up():
        run("systemctl", "stop", DB_UNIT, timeout=320)


def backup_now():
    run("systemctl", "start", BACKUP + ".service", timeout=1800)


def update_tools():
    run("apt-get", "update", "-q", timeout=180)
    run("apt-get", "install", "-y", "-q", "--only-upgrade", "-o", "Dpkg::Options::=--force-confold",
        *TOOL_PACKAGES, timeout=600)


def update_app(version):
    """Ask GitHub to run the release workflow, which has its own gate: only versions that passed dev."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{RELEASE_REPO}/actions/workflows/{RELEASE_WORKFLOW}/dispatches",
        data=json.dumps({"ref": "main", "inputs": {"version": version}}).encode(), method="POST",
        headers={"Authorization": "Bearer " + GITHUB_TOKEN.read_text().strip(), "User-Agent": "sre-runner",
                 "Accept": "application/vnd.github+json"})
    try:
        urllib.request.urlopen(req, timeout=30).close()
    except OSError as e:
        raise StepFailed(f"GitHub did not accept the release: {getattr(e, 'code', type(e).__name__)}") from None


def maintenance_on():
    MAINTENANCE.touch()


def maintenance_off():
    MAINTENANCE.unlink(missing_ok=True)


STEPS = {name: globals()[name] for name in policy.ACTIONS}   # fails at start-up if an action has no code


# ------------------------------------------------------------------ requests

def audit(**row):
    with open(AUDIT, "a") as f:
        f.write(json.dumps({"time": round(time.time(), 1), **row}) + "\n")


def work(job_id, name, params, by):
    started = time.time()
    try:
        # Set before a stop and cleared after a start, so the agent never "repairs" planned work.
        if name.startswith("stop_"):
            maintenance_on()
        STEPS[name](**params)
        if name == "start_all":
            maintenance_off()
        ok, message = True, "Finished."
    except (StepFailed, subprocess.TimeoutExpired, OSError, ValueError) as e:
        ok, message = False, str(e)[:400]
    seconds = round(time.time() - started, 1)
    audit(event="finished", id=job_id, action=name, params=params, by=by, ok=ok, message=message, seconds=seconds)
    with _lock:
        _job.update(running=False, ok=ok, message=message, seconds=seconds)


def request_action(name, params, by):
    with _lock:
        verdict = policy.evaluate(name, params, measure())
        known = isinstance(name, str) and name in policy.ACTIONS
        if not verdict.allowed:
            audit(event="refused", action=name if known else "unknown", by=by, message=verdict.reason)
            return {"ok": False, "message": verdict.reason}
        job_id = int(time.time() * 1000)
        _job.clear()
        _job.update(id=job_id, action=name, params=params, running=True)
        audit(event="started", id=job_id, action=name, params=params, by=by)
    threading.Thread(target=work, args=(job_id, name, params, by)).start()
    return {"ok": True, "message": "Started.", "id": job_id}


def handle(msg):
    op = msg.get("op")
    if op == "run":
        by = msg.get("by") if msg.get("by") in ("operator", "agent proposal, approved by operator") else "unknown"
        return request_action(msg.get("action"), msg.get("params", {}), by)
    if op == "state":
        s = measure()
        return {"ok": True, "state": vars(s), "job": dict(_job), "history": audit_rows()[-40:],
                "backup_timer": unit_state(BACKUP + ".timer") == "active", "server_minutes_up": round(time.monotonic() / 60),
                "database": {"service": unit_state(DB_UNIT), "listening": s.database_up, "starting": database_starting()}}
    return {"ok": False, "message": "Unknown request."}


class Handler(socketserver.StreamRequestHandler):
    timeout = 10

    def handle(self):
        uid = struct.unpack("3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        if uid not in self.server.allowed:
            return
        try:
            msg = json.loads(self.rfile.readline(4096))
            reply = handle(msg) if isinstance(msg, dict) else {"ok": False, "message": "Bad request."}
        except (ValueError, OSError, StepFailed, subprocess.TimeoutExpired) as e:
            reply = {"ok": False, "message": f"Could not check the server ({type(e).__name__})."}
        self.wfile.write(json.dumps(reply).encode() + b"\n")


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    STATE_DIR.mkdir(mode=0o700, exist_ok=True)
    pathlib.Path(SOCKET).unlink(missing_ok=True)
    agent = pwd.getpwnam(AGENT_USER)
    os.umask(0o177)
    server = Server(SOCKET, Handler)
    os.umask(0o077)
    server.allowed = {0, agent.pw_uid}
    os.chown(SOCKET, 0, agent.pw_gid)
    os.chmod(SOCKET, 0o660)
    server.serve_forever()


if __name__ == "__main__":
    main()
