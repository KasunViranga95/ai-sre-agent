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
5. An operator approves the proposal or picks another action.
6. The runner measures the real state, applies the [policy](../sre_agent/policy.py), runs the steps and waits until they have worked.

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
