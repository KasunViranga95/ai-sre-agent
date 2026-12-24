"""Makes public copies of the operators' Grafana dashboards. Run by public-grafana.sh; standard library only.

    python3 public_dashboards.py SOURCE_DIR OUTPUT_DIR PROD_TOKEN DEV_TOKEN PODS_TOKEN

Public Grafana dashboards cannot have variables, so each environment gets its own copy. Panels that list weak points are left out.
"""
import copy
import json
import pathlib
import re
import sys

WEAK_POINTS = re.compile(r"\boracle_(cve|custom|db|security|xdb)_")         # unpatched vulnerabilities, accounts, versions
HIDDEN_ALERTS = 'alertname!~"OracleSecurity.*|OracleXdb.*"'
PRIVATE = re.compile(r"cve|/etc/|\b10\.\d+\.\d+\.\d+", re.I)


def is_private(panel):
    return any(WEAK_POINTS.search(t.get("expr", "")) for t in panel.get("targets", []))


def query(expr, values):
    for name, value in values.items():
        expr = expr.replace("$" + name, value)
    expr = expr.replace('ALERTS{alertstate="firing"}', 'ALERTS{alertstate="firing",' + HIDDEN_ALERTS + "}")
    if re.search(r"\bprobe_(success|duration_seconds)\b", expr):      # show a name, not the private address
        expr = f'label_replace({expr}, "target", "$1 app", "environment", "(.+)")'
    return expr


def convert(source, uid, title, values, menu):
    d = copy.deepcopy(source)
    groups, last = [], None                    # a row and the panels under it
    for p in sorted(d["panels"], key=lambda p: (p["gridPos"]["y"], p["gridPos"]["x"])):
        if p["type"] == "row":
            last = [p] + p.pop("panels", [])
            p["collapsed"] = False
            groups.append(last)
        else:
            if last is None:
                groups.append(last := [])
            last.append(p)
    panels, y = [{"id": 9000, "type": "text", "title": "", "transparent": True, "gridPos": {"x": 0, "y": 0, "w": 24, "h": 2},
                  "options": {"mode": "markdown", "content": menu}}], 2
    for group in groups:
        kept = [p for p in group if not is_private(p)]
        if not [p for p in kept if p["type"] != "row"]:
            continue
        rows = sorted({p["gridPos"]["y"] for p in kept})
        place, at = {}, y                       # close the gaps that removed panels leave
        for top in rows:
            place[top] = at
            at += max(p["gridPos"]["h"] for p in kept if p["gridPos"]["y"] == top)
        for p in kept:
            p["gridPos"]["y"] = place[p["gridPos"]["y"]]
            p.pop("links", None)
            if PRIVATE.search(p.get("description") or ""):
                p.pop("description")
            for name, value in values.items():
                p["title"] = p.get("title", "").replace("$" + name, value)
            p["title"] = p["title"].replace(" - details: Kubernetes - Pods dashboard", "")
            for t in p.get("targets", []):
                t["expr"] = query(t.get("expr", ""), values)
        panels += kept
        y = at
    d.update(uid=uid, title=title, panels=panels, refresh="1m", links=[], tags=[], editable=False)
    d["templating"], d["annotations"] = {"list": []}, {"list": []}
    d.pop("id", None)
    return d


def main(source, out, *tokens):
    source, out = pathlib.Path(source), pathlib.Path(out)
    signals, pods = (json.loads((source / f).read_text()) for f in ("golden-signals.json", "k8s-pods.json"))
    names = ("Production", "Dev", "Kubernetes pods")

    def menu(here):
        return " &nbsp;|&nbsp; ".join(f"**{n}**" if n == here else f"[{n}](/public-dashboards/{t})" for n, t in zip(names, tokens, strict=True)) + \
            " &nbsp;|&nbsp; Read-only copy of the operators' dashboards"
    made = [convert(signals, "public-prod", "Server, Oracle and app: production", {"env": "prod"}, menu("Production")),
            convert(signals, "public-dev", "Server, Oracle and app: dev", {"env": "dev"}, menu("Dev")),
            convert(pods, "public-pods", "Kubernetes pods", {"namespace": ".*", "pod": ".*"}, menu("Kubernetes pods"))]
    for old in out.glob("*.json"):
        old.unlink()
    for d in made:
        text = json.dumps(d)
        if WEAK_POINTS.search(text) or re.search(r"\$(env|namespace|pod)\b", text):
            sys.exit(f"{d['uid']} still has a private panel or a variable")
        (out / f"{d['uid']}.json").write_text(text)
        print(d["uid"], len(d["panels"]), "panels")


if __name__ == "__main__":
    main(*sys.argv[1:])
