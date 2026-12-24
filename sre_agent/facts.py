"""Reads the state of the system from Prometheus and Alertmanager with fixed queries.

Nothing here reads logs, database tables or anything a user of the ERP typed.
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request

from pydantic import BaseModel

PROMETHEUS = os.environ.get("PROMETHEUS_URL", "http://127.0.0.1:9090")
ALERTMANAGER = os.environ.get("ALERTMANAGER_URL", "http://127.0.0.1:9093")
NS = {"prod": os.environ.get("NS_PROD", "tasks"), "dev": os.environ.get("NS_DEV", "tasks-dev")}
DEP = os.environ.get("APP_DEPLOYMENT", "tasks-app")


class AppFacts(BaseModel):
    healthy: bool | None = None          # None means "not known", never "fine"
    wanted: int | None = None
    ready: int | None = None
    restarts_1h: float | None = None
    out_of_memory: bool = False
    error_percent: float | None = None
    slowest_5_percent_seconds: float | None = None
    minutes_since_release: float | None = None


class Facts(BaseModel):
    time: float = 0
    monitoring_ok: bool = True
    maintenance: bool = False
    database_up: bool | None = None
    # The runner's own look at the database. It can differ from what monitoring says.
    database_starting: bool = False
    database_service: str | None = None          # systemd's word: active, inactive or failed
    database_listening: bool | None = None
    server_minutes_up: float | None = None
    prod: AppFacts = AppFacts()
    dev: AppFacts = AppFacts()
    cpu_percent: float | None = None
    memory_percent: float | None = None
    disk_percent: float | None = None
    hours_since_backup: float | None = None
    alerts: list[str] = []
    muted_alerts: list[str] = []


def _get(url):
    with urllib.request.urlopen(url, timeout=8) as r:
        return json.load(r)


def _value(query):
    result = _get(f"{PROMETHEUS}/api/v1/query?" + urllib.parse.urlencode({"query": query}))["data"]["result"]
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if value != value else round(value, 2)      # NaN means no data


def _app(env, now):
    where = f'namespace="{NS[env]}",deployment="{DEP}"'
    pods = f'namespace="{NS[env]}",pod=~"{DEP}-.*"'
    web = f'job="tasks-app",environment="{env}",uri!~"/actuator.*"'
    up = _value(f'probe_success{{job="probe_http",environment="{env}"}}')
    created = _value(f'max(kube_replicaset_created{{namespace="{NS[env]}"}})')
    integer = lambda x: None if x is None else int(x)       # noqa: E731
    return AppFacts(
        healthy=None if up is None else up == 1,
        wanted=integer(_value(f"kube_deployment_spec_replicas{{{where}}}")),
        ready=integer(_value(f"kube_deployment_status_replicas_available{{{where}}}")),
        restarts_1h=_value(f"sum(increase(kube_pod_container_status_restarts_total{{{pods}}}[1h]))"),
        out_of_memory=bool(_value(
            f'max(kube_pod_container_status_last_terminated_reason{{{pods},reason="OOMKilled"}})')),
        error_percent=_value(
            f'100*sum(rate(http_server_requests_seconds_count{{{web},status=~"5.."}}[5m]))'
            f"/sum(rate(http_server_requests_seconds_count{{{web}}}[5m]))"),
        slowest_5_percent_seconds=_value(
            f"histogram_quantile(0.95,sum by(le)(rate(http_server_requests_seconds_bucket{{{web}}}[5m])))"),
        minutes_since_release=None if created is None else round((now - created) / 60),
    )


def trends() -> dict:
    """CPU and memory use for the last hour, one point a minute."""
    now, out = int(time.time()), {}
    for name, query in (("cpu", '100*(1-avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))'),
                        ("memory", "100*(1-node_memory_MemAvailable_bytes/node_memory_MemTotal_bytes)")):
        try:
            r = _get(f"{PROMETHEUS}/api/v1/query_range?" + urllib.parse.urlencode(
                {"query": query, "start": now - 3600, "end": now, "step": 60}))["data"]["result"]
            out[name] = [[int(t), round(float(v), 1)] for t, v in r[0]["values"]] if r else []
        except (OSError, ValueError, KeyError):
            out[name] = []
    return out


def collect(maintenance=False, runner: dict | None = None) -> Facts:
    now, runner = time.time(), runner or {}
    database = runner.get("database") or {}
    try:
        alerts = _get(f"{ALERTMANAGER}/api/v2/alerts")
        label = lambda a: " ".join(filter(None, (a["labels"]["alertname"], a["labels"].get("environment"))))  # noqa: E731
        firing = sorted({label(a) for a in alerts if a["status"]["state"] == "active"})
        muted = sorted({label(a) for a in alerts if a["status"]["state"] == "suppressed"})
        db = _value("oracledb_up")
        backup = _value('erp_backup_last_success_timestamp_seconds{environment="prod"}')
        return Facts(
            time=now, maintenance=maintenance,
            database_up=None if db is None else db == 1, database_starting=bool(database.get("starting")) and db != 1,
            database_service=database.get("service"), database_listening=database.get("listening"),
            server_minutes_up=runner.get("server_minutes_up"),
            prod=_app("prod", now), dev=_app("dev", now),
            cpu_percent=_value('100*(1-avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))'),
            memory_percent=_value("100*(1-node_memory_MemAvailable_bytes/node_memory_MemTotal_bytes)"),
            disk_percent=_value('100*(1-node_filesystem_avail_bytes{mountpoint="/"}/node_filesystem_size_bytes{mountpoint="/"})'),
            hours_since_backup=None if backup is None else round((now - backup) / 3600, 1),
            alerts=firing, muted_alerts=muted,
        )
    except (OSError, ValueError, KeyError):
        return Facts(time=now, monitoring_ok=False, maintenance=maintenance)
