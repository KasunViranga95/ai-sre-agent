#!/usr/bin/python3 -I
"""Privileged runner: the only part that can change the server.

Runs as root on the host and listens on a Unix socket. It accepts an action NAME, measures the real state
itself, asks the policy, and runs fixed commands. It never runs text it was given. Standard library only.
"""
import collections
import datetime
import hashlib
import json
import os
import pathlib
import pwd
import re
import shutil
import socket
import socketserver
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import urllib.error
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
DB_ALERT_LOG = os.environ.get("DB_ALERT_LOG", "/opt/oracle/diag/rdbms/free/FREE/trace/alert_FREE.log")
DB_PORT = int(os.environ.get("DB_PORT", "1539"))
BACKUP = os.environ.get("BACKUP_UNIT", "erp-backup")
BACKUP_TOOL = os.environ.get("BACKUP_TOOL", "/usr/local/sbin/erp-backup")
ORACLE_HOME = os.environ.get("ORACLE_HOME", "/opt/oracle/product/26ai/dbhomeFree")
ORACLE_SID = os.environ.get("ORACLE_SID", "FREE")
DB_SCHEMA = os.environ.get("DB_SCHEMA", "TASKS_OWNER")
PDB = {"prod": os.environ.get("PDB_PROD", "FREEPDB1"), "dev": os.environ.get("PDB_DEV", "DEVPDB")}
DB_LIMIT_GB = 12             # Oracle Free stops accepting data above this
LOG_DAYS = 14
TOOL_PACKAGES = ("grafana", "ntfy")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.:-]{0,100}")
NOT_PATCHED = re.compile(r"docker|containerd|runc|k3s|oracle|linux-(image|modules)")     # updating these stops containers or needs a plan
REBOOT_FLAG = pathlib.Path("/var/run/reboot-required")
K3S = pathlib.Path("/usr/local/bin/k3s")
K3S_DB = pathlib.Path("/var/lib/rancher/k3s/server/db/state.db")
K3S_CHANNEL = "https://update.k3s.io/v1-release/channels/stable"
K3S_FILES = "https://github.com/k3s-io/k3s/releases/download/"
K3S_VERSION = re.compile(r"v1\.(\d{1,3})\.(\d{1,3})\+k3s(\d{1,2})")
KUBECTL = ("/usr/local/bin/k3s", "kubectl")

_lock = threading.Lock()
_job = {"id": 0, "running": False}


class StepFailed(Exception):
    pass


def run(*argv, timeout=60, check=True, text=""):
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=text,
                       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive",
                            "NEEDRESTART_SUSPEND": "1",      # an update must never restart Oracle or Kubernetes by itself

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


def restart_database():
    """Brings back exactly what ran before. Maintenance is on meanwhile, so the agent does not report the planned outage."""
    before, timer, quiet = {e: replicas(e) for e in policy.ENVS}, unit_state(BACKUP + ".timer") == "active", MAINTENANCE.exists()
    maintenance_on()
    try:
        run("systemctl", "stop", BACKUP + ".timer")
        for env in policy.ENVS:
            if before[env]:
                stop_app(env)
        run("systemctl", "stop", DB_UNIT, timeout=320)
        start_database()
        for env in policy.ENVS:
            if before[env]:
                scale(env, before[env])
                wait_ready(env)
        if timer:
            run("systemctl", "start", BACKUP + ".timer")
    finally:
        if not quiet:
            maintenance_off()           # also after a failure: then the agent must report it


def oracle(tool, *args, pdb=None, text="", timeout=120):
    env = [f"ORACLE_HOME={ORACLE_HOME}", f"ORACLE_SID={ORACLE_SID}", "NLS_LANG=AMERICAN_AMERICA.AL32UTF8"] + ([f"ORACLE_PDB_SID={pdb}"] if pdb else [])
    return run("runuser", "-u", "oracle", "--", "env", "-C", "/", *env, f"{ORACLE_HOME}/bin/{tool}", *args, text=text, timeout=timeout)


def sql(text, pdb=None, timeout=120):
    """Only the fixed statements in this file ever get here."""
    return oracle("sqlplus", "-s", "-L", "/", "as", "sysdba", pdb=pdb, timeout=timeout,
                  text="whenever sqlerror exit failure\nset pages 0 lines 200 feedback off heading off trimspool on\n" + text + "\nexit\n")


HEALTH = f"""select 'version='||version_full from v$instance;
select 'size='||to_char(nvl(sum(bytes),0)/1073741824,'fm9990.0') from cdb_segments where con_id>2;
select 'fullest='||to_char(round(max(used_percent)),'fm990') from cdb_tablespace_usage_metrics;
select 'broken='||count(*) from cdb_objects where owner='{DB_SCHEMA}' and status='INVALID';
select 'blocked='||count(*) from v$session where blocking_session is not null;"""


def check_database():
    found = dict(re.findall(r"^(\w+)=([\d.]+)$", sql(HEALTH), re.M))
    if set(found) != {"version", "size", "fullest", "broken", "blocked"}:
        raise StepFailed("the database gave an incomplete answer")
    size, full, broken, blocked = float(found["size"]), int(found["fullest"]), int(found["broken"]), int(found["blocked"])
    problems = [text for bad, text in ((size > DB_LIMIT_GB * .8, "it is close to its size limit"), (full > 85, "a storage area is nearly full"),
                                       (broken, "some objects are broken, Tune database can repair them"), (blocked, "sessions are blocking each other")) if bad]
    return (f"{'Needs attention: ' + '; '.join(problems) if problems else 'Healthy'}. Oracle {found['version']}, {size} of {DB_LIMIT_GB} GB used, "
            f"fullest storage area {full}%, broken objects {broken}, blocked sessions {blocked}.")


def tune_database(env):
    sql(f"begin dbms_stats.gather_schema_stats('{DB_SCHEMA}'); dbms_utility.compile_schema('{DB_SCHEMA}', compile_all => false); end;\n/",
        pdb=PDB[env], timeout=900)
    return "Statistics are fresh."


def test_backup(env):
    run(BACKUP_TOOL, "test", env, timeout=1800)
    return "The newest backup restores without errors. The temporary copy was removed."


def prepare_database_upgrade():
    health = check_database()
    if not health.startswith("Healthy"):
        raise StepFailed("not ready. " + health)
    free = shutil.disk_usage("/").free // 10**9
    if free < 15:
        raise StepFailed(f"not ready: {free} GB of disk space is free, and an upgrade needs 15")
    backup_now()
    for env in policy.ENVS:
        test_backup(env)
    return f"Ready. Both new backups restore, and {free} GB of disk is free. {health.split('. ')[1]}. Next: a snapshot of the server, then follow the guide."


def k3s_version():
    found = K3S_VERSION.search(run(str(K3S), "--version"))
    if not found:
        raise StepFailed("the installed Kubernetes version is not readable")
    return found


def newest_k3s():
    """The stable channel answers with a redirect to the release. Only the version number in it is used."""
    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_):
            return None
    try:
        urllib.request.build_opener(Stay).open(K3S_CHANNEL, timeout=20).close()
        where = ""
    except urllib.error.HTTPError as e:
        where = e.headers.get("Location", "")
    except OSError as e:
        raise StepFailed(f"the list of Kubernetes versions is not reachable ({type(e).__name__})") from None
    found = K3S_VERSION.fullmatch(where.rsplit("/", 1)[-1].replace("%2B", "+"))
    if not found:
        raise StepFailed("the newest Kubernetes version is not readable")
    return found


def numbers(version):
    return tuple(int(n) for n in version.groups())


def check_kubernetes():
    nodes = json.loads(run(*KUBECTL, "get", "nodes", "-o", "json"))["items"]
    ready = all(any(c["type"] == "Ready" and c["status"] == "True" for c in n["status"]["conditions"]) for n in nodes)
    pods = json.loads(run(*KUBECTL, "get", "pods", "-A", "-o", "json"))["items"]
    bad = [p for p in pods if p["status"].get("phase") != "Succeeded" and not all(c["ready"] for c in p["status"].get("containerStatuses", [{"ready": False}]))]
    now, new = k3s_version(), newest_k3s()
    update = f"Version {new[0]} is available" if numbers(new) > numbers(now) else "This is the newest stable version"
    return f"{'Healthy' if ready and not bad else 'Needs attention'}. Kubernetes {now[0]}. {update}. Containers not ready: {len(bad)} of {len(pods)}."


def download(url):
    try:
        with urllib.request.urlopen(url, timeout=120) as r:
            return r.read(200_000_000)
    except OSError as e:
        raise StepFailed(f"the download failed ({type(e).__name__})") from None


def wait_kubernetes(version):
    for _ in range(60):
        try:
            nodes = json.loads(run(*KUBECTL, "get", "nodes", "-o", "json"))["items"]
            if nodes and all(n["status"]["nodeInfo"]["kubeletVersion"] == version and
                             any(c["type"] == "Ready" and c["status"] == "True" for c in n["status"]["conditions"]) for n in nodes):
                break
        except (StepFailed, ValueError, subprocess.TimeoutExpired):
            pass
        time.sleep(5)
    else:
        raise StepFailed("Kubernetes was not ready after 5 minutes")
    for env in policy.ENVS:
        if replicas(env):
            wait_ready(env)


def upgrade_kubernetes():
    now, new = k3s_version(), newest_k3s()
    if numbers(new) <= numbers(now):
        return f"Nothing to do: {now[0]} is the newest stable version."
    if numbers(new)[0] - numbers(now)[0] > 1:       # Kubernetes supports one minor version at a time
        raise StepFailed(f"{new[0]} is more than one step ahead of {now[0]}. A person must install the versions between")
    base = K3S_FILES + new[0].replace("+", "%2B") + "/"
    sums = dict(reversed(line.split()) for line in download(base + "sha256sum-amd64.txt").decode().splitlines() if len(line.split()) == 2)
    program = download(base + "k3s")
    if not sums.get("k3s") or hashlib.sha256(program).hexdigest() != sums["k3s"]:
        raise StepFailed("the download does not match its checksum. Nothing was changed")
    keep = STATE_DIR / "kubernetes-before-upgrade"
    keep.mkdir(mode=0o700, exist_ok=True)
    shutil.copy2(K3S, keep / "k3s")
    source, copy = sqlite3.connect(f"file:{K3S_DB}?mode=ro", uri=True), sqlite3.connect(keep / "state.db")
    try:
        source.backup(copy)
    finally:
        source.close()
        copy.close()
    fresh = K3S.with_name("k3s.new")
    fresh.write_bytes(program)
    fresh.chmod(0o755)
    try:
        os.replace(fresh, K3S)
        run("systemctl", "restart", "k3s", timeout=300)      # running containers stay up
        wait_kubernetes(new[0])
    except (StepFailed, subprocess.TimeoutExpired, OSError):
        run("systemctl", "stop", "k3s", timeout=300, check=False)
        shutil.copy2(keep / "k3s", fresh)
        os.replace(fresh, K3S)
        for ending in ("-wal", "-shm"):
            pathlib.Path(f"{K3S_DB}{ending}").unlink(missing_ok=True)
        shutil.copyfile(keep / "state.db", K3S_DB)
        run("systemctl", "start", "k3s", timeout=300)
        wait_kubernetes(now[0])
        raise StepFailed(f"{new[0]} did not work. {now[0]} was put back and is healthy") from None
    return f"Upgraded from {now[0]} to {new[0]}. The app is healthy."


def clean_database_logs():
    home = pathlib.Path(DB_ALERT_LOG).parent.parent                # .../diag/rdbms/NAME/SID
    size = lambda: sum(f.stat().st_size for f in home.rglob("*") if f.is_file())  # noqa: E731
    before = size()
    out = oracle("adrci", f"exec=set base {home.parents[3]}; set homepath {home.relative_to(home.parents[3])}; purge -age {LOG_DAYS * 1440}", timeout=600)
    if "DIA-" in out:
        raise StepFailed("Oracle's log tool reported an error")
    return f"Freed {max(0, before - size()) // 1_000_000} MB. Files from the last {LOG_DAYS} days were kept."


def update_system():
    backup_now()                        # stops here if the backup fails
    run("apt-get", "update", "-q", timeout=180)
    names = re.findall(r"^Inst (\S+)", run("apt-get", "-s", "upgrade", timeout=120), re.M)
    chosen = [n for n in names if PACKAGE.fullmatch(n) and not NOT_PATCHED.search(n)]
    if chosen:
        run("apt-get", "install", "-y", "-q", "--only-upgrade", "--no-remove", "-o", "Dpkg::Options::=--force-confold", *chosen, timeout=1800)
    restart = " The server needs a planned restart to finish." if REBOOT_FLAG.exists() else ""
    left = f" {len(names) - len(chosen)} left for a person." if len(names) > len(chosen) else ""
    return f"Backup made. {len(chosen)} package{'' if len(chosen) == 1 else 's'} updated.{left}{restart}"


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


# ------------------------------------------------------------------ evidence for the root cause

# Only these patterns leave the logs. The text is written here, so nothing typed into the app can reach the agent or its model.
ORA_CODE = re.compile(r"\bORA-\d{5}\b")
EXCEPTION = re.compile(r"\b[A-Z][A-Za-z]{3,50}(?:Exception|Error)\b")
SUDO = re.compile(r"\s*([a-z_][a-z0-9_-]{0,31}) : .*?COMMAND=(.*)", re.S)
OOM = re.compile(r"Killed process \d+ \(([A-Za-z0-9_.-]{1,30})\)")
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+[+-]\d\d:\d\d")
ALERT_LINES = ((re.compile(r"Shutting down ORACLE instance \((immediate|normal|transactional|abort)\)"), "db_shutdown", "Oracle received a normal shutdown request ({})"),
               (re.compile(r"terminating the instance"), "db_terminated", "Oracle ended itself because of an internal error"),
               (re.compile(r"Starting ORACLE instance"), "db_started", "Oracle started"))
POD_REASONS = {"OOMKilled": "used more memory than its limit and was ended", "Error": "ended with an error", "ContainerCannotRun": "could not run"}


def journal(since, until, *match):
    out = run("journalctl", *match, "--since", f"@{int(since)}", "--until", f"@{int(until)}", "-o", "json", "--no-pager", "-n", "3000", check=False)
    for line in out.splitlines():
        try:
            row = json.loads(line)
            if isinstance(row.get("MESSAGE"), str):
                yield int(row["__REALTIME_TIMESTAMP"]) / 1e6, row["MESSAGE"]
        except (ValueError, KeyError):
            continue


def manual_commands(env, since, until):
    """Who changed the app or the database by hand. Gives the user name and the kind of command, never the command."""
    for at, message in journal(since, until, "_COMM=sudo"):
        found = SUDO.match(message)
        if not found:
            continue
        user, command = found.groups()
        words = command.split()
        if env and "kubectl" in command and NAMESPACE[env] in [w.split("=")[-1] for w in words] and \
                {"scale", "delete", "rollout", "apply", "edit", "patch"} & set(words):
            verb = "changed the number of copies" if "scale" in words else "changed the application"
            yield {"time": at, "source": "Server log", "code": "manual_app", "user": user, "text": f"User '{user}' {verb} with a command on the server"}
        if "systemctl" in command and {"stop", "restart", "kill"} & set(words) and any(w.removesuffix(".service") == DB_UNIT.removesuffix(".service") for w in words):
            yield {"time": at, "source": "Server log", "code": "manual_db", "user": user, "text": f"User '{user}' stopped or restarted the database service"}


def database_log(since, until):
    path = pathlib.Path(DB_ALERT_LOG)
    if not path.is_file():
        return
    with open(path, "rb") as f:
        f.seek(max(0, path.stat().st_size - 500_000))
        lines = f.read().decode(errors="replace").splitlines()
    at, codes = 0.0, collections.Counter()
    for line in lines:
        if STAMP.match(line):
            at = datetime.datetime.fromisoformat(line.strip()[:32]).timestamp()
        elif since <= at <= until:
            codes.update(ORA_CODE.findall(line))
            for pattern, code, text in ALERT_LINES:
                hit = pattern.search(line)
                if hit:
                    yield {"time": at, "source": "Database alert log", "code": code, "text": text.format(*hit.groups())}
    for code, n in codes.most_common(3):
        yield {"time": None, "source": "Database alert log", "code": "ora", "text": f"Error {code}, {n} time{'s' if n > 1 else ''}"}


def app_state(env):
    pods = json.loads(run(*KUBECTL, "-n", NAMESPACE[env], "get", "pods", "-o", "json") or "{}").get("items", [])
    for pod in pods:
        name = pod["metadata"]["name"]
        if not name.startswith(DEPLOYMENT):
            continue
        for c in pod.get("status", {}).get("containerStatuses", []):
            last = c.get("lastState", {}).get("terminated")
            if last and last.get("reason") in POD_REASONS:
                at = datetime.datetime.fromisoformat(last["finishedAt"].replace("Z", "+00:00")).timestamp()
                yield {"time": at, "source": "Kubernetes", "code": "pod_ended",
                       "text": f"A copy {POD_REASONS[last['reason']]} (exit code {int(last.get('exitCode', 0))})"}
        log = run(*KUBECTL, "-n", NAMESPACE[env], "logs", name, "--tail=500", "--since=30m", check=False)
        found = collections.Counter(ORA_CODE.findall(log)) + collections.Counter(EXCEPTION.findall(log))
        for code, n in found.most_common(3):
            yield {"time": None, "source": "Application log", "code": "app_error", "text": f"{code}, {n} time{'s' if n > 1 else ''} in one copy"}


def evidence(kind, env, since, until):
    """What the server, Kubernetes, the app log and the database log say about an incident."""
    out = list(manual_commands(env, since, until))
    for at, message in journal(since, until, "-k"):
        hit = OOM.search(message)
        if hit:
            out.append({"time": at, "source": "Server log", "code": "server_oom", "text": f"Linux ended the process '{hit[1]}' because memory ran out"})
    if kind.startswith("database"):
        out += database_log(since, until)
    if env in policy.ENVS and kind != "app_stopped":
        out += app_state(env)
    return sorted(out, key=lambda e: e["time"] or until)[-20:]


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
        result = STEPS[name](**params)
        if name == "start_all":
            maintenance_off()
        ok, message = True, result or "Finished."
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
    if op == "evidence":
        since, until, env = msg.get("since"), msg.get("until"), msg.get("env")
        if env not in (None, *policy.ENVS) or not all(isinstance(t, (int, float)) for t in (since, until)) or not 0 <= until - since <= 86400:
            return {"ok": False, "message": "Bad request."}
        return {"ok": True, "evidence": evidence(str(msg.get("kind")), env, since, until)}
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
