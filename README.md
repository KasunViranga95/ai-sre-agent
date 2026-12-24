# AI SRE Agent

[![CI](https://github.com/KasunViranga95/ai-sre-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/KasunViranga95/ai-sre-agent/actions/workflows/ci.yml)

An agent that watches a real application and its database, finds the root cause of problems, and can start,
stop, restart, scale and update them. **The LLM proposes, ordinary code decides, a person approves.**

It runs against a live system: a Spring Boot ERP on Kubernetes (k3s) with an Oracle database.

## Try it

**[Open the live demo](https://sre.207-11-162-46.sslip.io)** and sign in with either read-only account:

| Name | Password |
|---|---|
| `demo` | `demo-readonly` |
| `recruiter` | `recruiter-readonly` |

You see the same pages as an operator, with the real controls locked.

The [Grafana dashboards](https://grafana.207-11-162-46.sslip.io) show live measurements for production, dev and Kubernetes. They need no account.

<details><summary>Screenshot of the production dashboard</summary>

![Grafana dashboard for production](docs/img/grafana.png)

</details>

The [ticket dashboard](https://sre.207-11-162-46.sslip.io/#tickets) lists alerts, incidents and problems, organised like an IT service desk.

Then open **Simulator**: break a made-up system, start the suggested workaround, read the root cause report, and try to
make the agent do something dangerous. The other pages show the real system, and nothing in the demo can change it.

![Overview of the live system](docs/img/overview.png)

When something breaks, the agent says so at once and suggests what to do:

![A problem with its suggested workaround](docs/img/problem.png)

Operators choose an environment first. Actions that affect both are kept apart:

![Controls with production selected](docs/img/controls.png)

Every incident ends with a report:

![Incident report with root cause and timeline](docs/img/report.png)

*Screenshots show simulated data.* See a [sample RCA report (PDF)](docs/sample-rca-report.pdf).

## What it does

| | |
|---|---|
| **Monitor** | Reads Prometheus and Alertmanager every 30 seconds, including alerts that are muted because their cause is already firing |
| **Diagnose** | Fixed rules find the root cause. Claude explains it in more depth and answers questions, if an API key is set |
| **Alert** | Opens an incident after two failed checks and shows it on every page |
| **Work around** | Suggests a workaround for each problem. An operator starts it with one button, and the agent checks that it helped |
| **Investigate** | Collects evidence from the server, Kubernetes, the application log and the database log, such as who ran a manual stop |
| **Report** | Writes a root cause analysis as PDF: summary, impact, times to detect and restore, timeline, "five whys", evidence, actions, sign-off |
| **Ticket** | Gives each problem an alert, incident and problem number with a priority. Operators acknowledge alerts and create incidents. Tickets are copied to ServiceNow if connected |
| **Start, stop, restart, scale** | Application and database, in a safe order: the database never stops under a running app. The operator picks dev or production |
| **Care for the database** | Checks health, refreshes statistics, backs up, proves that a backup restores, cleans old logs, and prepares an upgrade |
| **Patch and upgrade** | Installs Ubuntu updates after a backup, upgrades Kubernetes and puts the old version back if that fails, and releases app versions that passed dev |
| **Record** | Keeps every incident, action and refusal |

## How it stays safe

```mermaid
flowchart LR
  M[Prometheus and Alertmanager] --> C
  subgraph Private, VPN only
    C[Console: rules and Claude] -->|action name only| R[Runner: policy gate]
  end
  O[Operator] -->|approves| C
  R -->|fixed commands| S[App and database]
  C -->|selected status fields| F[(Snapshot file)]
  subgraph Public
    V[Viewer: read-only, no internet access]
  end
  F --> V
  P[Demo visitor] --> V
```

- **No free-form commands.** The model can only name one of 22 actions. It never writes shell or SQL.
- **The gate does not trust the caller.** The privileged runner measures the real state itself, then applies the
  [policy](sre_agent/policy.py): limits, order, free memory, running backups and releases, and a kill switch.
- **Every change needs a person.** Stops also need a typed confirmation.
- **The public demo cannot act.** It shows the controls, but has no code that could run them. It is a separate container with no route to the internet, the console or the
  runner. It sees one file with selected fields.
- **It works without the LLM.** If Claude is unavailable or gives an unusable answer, the rules' diagnosis stands.

More in [Security](docs/security.md) and [Architecture](docs/architecture.md).

## Built with

Python 3.12, FastAPI, the Anthropic SDK (Claude Opus 5.6 with structured outputs), SQLite, ReportLab, Docker, systemd, Caddy,
Prometheus, and plain JavaScript with a strict content security policy.

## Run the tests

You need Docker.

```bash
docker build -f deploy/Dockerfile --target test -t ai-sre-agent:test . && docker run --rm ai-sre-agent:test
```

The 184 tests cover the policy, workarounds, root cause reports, attack attempts, forged sessions, unusable model answers, and the order of start and stop steps.

## Try it on your computer

This starts the public viewer without any server behind it. The simulator works fully; the status page stays empty.

```bash
docker build -f deploy/Dockerfile --target app -t ai-sre-agent:local . && docker run --rm -p 127.0.0.1:8096:8096 -e INSECURE_COOKIE=1 ai-sre-agent:local uvicorn sre_agent.viewer:app --host 0.0.0.0 --port 8096
```

Open <http://localhost:8096>. To install it on a server, see [Operations](docs/operations.md).

## Limits

- Built for one server and one application. Names and ports are settings, but the rules assume this layout.
- Kubernetes upgrades and the way back are tested only in simulation, because the server already runs the newest version.
- It does not install new Oracle releases or restart the server. A person does, following the [guide](docs/operations.md#patching).
- It never repairs anything by itself. That is deliberate: there is one database and no standby.
- It takes only error codes and known messages from logs. A report therefore states its confidence and lists what a person still has to find out.
- The ServiceNow link is tested against a stand-in that follows ServiceNow's documented API, not yet against a live instance.

## License

[MIT](LICENSE)
