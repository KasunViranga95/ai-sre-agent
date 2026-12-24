"""The public copies of the dashboards must not show weak points or keep variables."""
import importlib.util
import json
import pathlib

import pytest

spec = importlib.util.spec_from_file_location("public_dashboards", pathlib.Path(__file__).parent.parent / "deploy/public_dashboards.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def panel(kind, title, y, expr=""):
    return {"type": kind, "title": title, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1 if kind == "row" else 4}, "links": [{"url": "/d/x"}],
            "description": "See /etc/secret.csv", "targets": [{"expr": expr}] if expr else []}


@pytest.fixture
def made(tmp_path):
    signals = [panel("row", "Alerts", 0), panel("table", "Firing", 1, 'ALERTS{alertstate="firing"}'),
               panel("row", "Patches", 5), panel("stat", "Open CVEs", 6, "count(oracle_cve_open == 1)"),
               panel("row", "App ($env)", 10), panel("stat", "Up", 11, 'up{environment="$env"}'), panel("stat", "Speed", 15, "probe_duration_seconds")]
    (tmp_path / "golden-signals.json").write_text(json.dumps({"id": 7, "panels": signals, "templating": {"list": [1]}}))
    (tmp_path / "k8s-pods.json").write_text(json.dumps({"panels": [panel("stat", "Pods", 0, 'x{namespace=~"$namespace",pod=~"$pod"}')]}))
    out = tmp_path / "out"
    out.mkdir()
    m.main(tmp_path, out, "a" * 32, "b" * 32, "c" * 32)
    return {f.stem: json.loads(f.read_text()) for f in out.glob("*.json")}


def test_weak_points_and_private_text_are_left_out(made):
    text = json.dumps(made)
    assert "cve" not in text.lower() and "Patches" not in text and "/etc/" not in text and "/d/x" not in text
    assert "OracleSecurity" in made["public-prod"]["panels"][2]["targets"][0]["expr"]


def test_probes_never_show_a_private_address():
    for expr in ('probe_success{job="probe_http",environment="$env"}', 'probe_duration_seconds{job="probe_http"}'):
        assert m.query(expr, {"env": "prod"}).startswith('label_replace(') and '"target", "$1 app"' in m.query(expr, {"env": "prod"})


def test_variables_become_values_and_gaps_close(made):
    prod = made["public-prod"]["panels"]
    assert [p["title"] for p in prod] == ["", "Alerts", "Firing", "App (prod)", "Up", "Speed"]
    assert [p["gridPos"]["y"] for p in prod] == [0, 2, 3, 7, 8, 12]
    assert prod[4]["targets"][0]["expr"] == 'up{environment="prod"}' and 'environment="dev"' in json.dumps(made["public-dev"]).replace("\\", "")
    assert made["public-pods"]["panels"][1]["targets"][0]["expr"] == 'x{namespace=~".*",pod=~".*"}' and made["public-prod"]["templating"] == {"list": []}
