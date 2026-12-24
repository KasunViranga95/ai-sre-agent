# Architecture

## Parts

| Part | Runs as | Can do | Cannot do |
|---|---|---|---|
| **Runner** ([`runner/sre_runner.py`](../runner/sre_runner.py)) | `root`, systemd service, standard library only | Run fixed commands after the policy allows them | Accept commands, listen on the network |
| **Console** ([`sre_agent/console.py`](../sre_agent/console.py)) | Unprivileged container, VPN address | Collect, diagnose, ask the runner by action name | Change the system directly |
| **Viewer** ([`sre_agent/viewer.py`](../sre_agent/viewer.py)) | Unprivileged container, public through Caddy | Show a snapshot, run the sandbox | Reach the internet, console, runner or any key |

The important split is between the console and the runner. The console talks to people and to an LLM, so it is
treated as something that could be tricked. The runner is small, takes a name from a list, and checks everything again.

## From problem to repair

1. Every 30 seconds the console runs fixed queries and builds one `Facts` object. Missing data is `null`, never "healthy".
2. [Rules](../sre_agent/diagnose.py) find the root cause. When the database is down, app failures become evidence instead of separate incidents.
3. A problem seen twice in a row opens an incident. One failed check does not.
   While the database is starting, incidents neither open nor close: its monitoring tool can take 5 minutes to reconnect,
   so the runner checks the service and port directly. After 7 minutes, monitoring is believed again.
4. Claude receives the facts and the rules' result, and returns a diagnosis in a fixed format with at most one proposed repair.
5. The page alerts the operator and shows the suggested workaround. The operator starts it or picks another action.
6. The runner measures the real state, applies the [policy](../sre_agent/policy.py), runs the steps and waits until they have worked.
7. Two good checks close the incident. If it is still open 10 minutes after the workaround, the agent says that it did not help.

## The report and root cause

[`report.py`](../sre_agent/report.py) builds each report from what was recorded: the facts when the incident began and its timeline.
It works without the LLM, and Claude's analysis is added when available.

The report keeps three things apart: what was **measured**, the **root cause** with a confidence level, and what is **still unknown**.
For example, the state of the database service separates a normal stop from a crash:

| Service state | Root cause in the report |
|---|---|
| Stopped | Someone stopped it with a normal command. It did not crash |
| Marked as running, but not answering | Points to a crash or an ended process |
| Failed | The service could not start or stop |

After a crash the service still counts as running, so a plain start does nothing. The runner restarts it instead.

A workaround request names its incident. The console refuses it if the incident has changed or closed since the page was drawn.

## Evidence

When an incident opens, the console asks the runner for evidence from the last 20 minutes:

| Source | What it can show |
|---|---|
| Server log | Which user changed the app or stopped the database by hand, or that Linux ended a process because memory ran out |
| Kubernetes | Why a copy ended, and its exit code |
| Application log | Oracle error codes and exception names, with counts |
| Database alert log | A normal shutdown, an internal error, and Oracle error codes |

Raw log lines never leave the runner. It matches fixed patterns and writes its own text, so nothing a user typed into the
application can reach the agent, the model or a ticket.

## Tickets

| Number | Meaning | Closed when |
|---|---|---|
| `ALT` | The alert: something was detected | |
| `INC` | The incident: service is interrupted | Monitoring confirms recovery |
| `PRB` | The problem: the root cause. Repeated incidents of one kind share it | A person finishes the actions in the report |

Operators can acknowledge an alert, which stops its pop-up and records who saw it and when. They can also create an incident for a
problem that monitoring did not find, and resolve it with its cause and fix. An incident that monitoring opened closes only when
monitoring confirms recovery. Incidents created by a person never appear in the public demo, because people can type anything.

Priority comes from impact and urgency, as in ITIL. Without ServiceNow these numbers are the agent's own.

With [ServiceNow](servicenow.md), the [link](../sre_agent/servicenow.py) runs beside the watch loop and saves each step, so a lost
connection continues where it stopped and creates no duplicates. A new alert goes to ServiceNow before the agent shows it, but
waits at most 10 seconds. A ServiceNow failure never stops an alert or a repair.

## Shared and separate

Dev and production have their own application copies and their own database inside Oracle. They share one Oracle, one Kubernetes and one server.

| Chosen environment only | Affects both |
|---|---|
| Start, stop, restart and scale the app; tune the database; test a backup; release (production) | Start, stop and restart Oracle; health check; backup; logs; Kubernetes; server updates |

**Restart database** remembers how many copies ran, stops them, restarts Oracle and brings back the same number. If it fails,
maintenance mode ends anyway, so the agent reports the outage instead of hiding it.

**Upgrade Kubernetes** goes to the newest stable k3s, at most one minor version up:

```mermaid
flowchart LR
  A[Download] --> B{Checksum right?}
  B -->|no| X[Stop, nothing changed]
  B -->|yes| C[Save program and data] --> D[Install and restart k3s]
  D --> E{Server and app ready?}
  E -->|yes| F[Done]
  E -->|no| G[Put back the saved version]
```

Containers keep running while k3s itself restarts.

## Public links

| Site | What visitors reach |
|---|---|
| Agent demo | The read-only viewer: every page an operator has, with locked controls |
| Grafana | Copies of the operators' dashboards in a second Grafana. [`public_dashboards.py`](../deploy/public_dashboards.py) makes them and leaves out panels about weak points. The operators' Grafana is not connected to it |
| Application (optional) | The dev environment. Caddy refuses every request that would change something |

Everything else is on the VPN.

## Choices

**Why rules and an LLM?** Rules are instant, free, testable and right for known failures. The LLM helps with wording,
unusual combinations and questions. The agent must still work when the LLM does not.

**Why is the policy shared code?** The runner, the console and the public sandbox import the same file. The sandbox
therefore shows the real behaviour. Only the runner's answer counts.

**Why a snapshot file?** The public site needs data but must not have a connection it could misuse. A read-only file
mount gives it exactly that.

**Why does a stop turn maintenance on?** Otherwise the agent would report planned work as an incident and propose to undo it.

**Why pause the backup timer on a stop?** The backup service requires the database service, so systemd would start the
database again in the middle of the night. A real stop test showed that risk.

## Claude

- Model: `claude-opus-5-6` (setting `AGENT_MODEL`). It needs 30-day data retention at the provider.
- Uses structured outputs, so the action must be one of the listed names. Refused, cut-off or invalid answers are dropped.
- Server-side fallback is on: if safety filters wrongly decline a request, another Claude model answers it.
- At most 40 calls a day (setting `AGENT_DAILY_LIMIT`).
