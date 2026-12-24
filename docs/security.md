# Security

## What could go wrong, and what prevents it

| Threat | Protection |
|---|---|
| The model is wrong or invents an action | Only listed actions exist, each with fixed parameter values. A person approves |
| Text in the data tries to instruct the model (prompt injection) | The agent reads metrics, alert names, and fixed patterns from logs. It never sees raw log lines or app data. Even a fooled model can only name a listed action |
| The console is broken into | It holds no root access. The runner still enforces order, limits and the kill switch. An intruder could request listed actions, including a stop |
| Someone attacks the public demo | Separate container: no outbound internet, no keys, no runner socket, read-only disk, memory and CPU limits |
| The public demo leaks private details | The snapshot copies named fields only. Names of people, versions, output of failed programs, incidents typed by people, and ServiceNow addresses stay private |
| Someone uses the public demo to act | Visitors see the controls, but the public server has no routes for actions, no connection to the runner, and only reads one file |
| Someone attacks the public Grafana | Separate Grafana with an administrator password that nobody keeps. Caddy passes on only shared dashboards, and visitors cannot write queries or see them. Limits on CPU and memory protect the application |
| The public dashboards help an attacker | Unpatched vulnerabilities, database accounts, versions and security alerts are left out. A copy that still contains them is not published |
| Someone attacks the public application | Dev only. Caddy refuses every change, and hides monitoring, user administration and first-time setup |
| An update restarts the database by surprise | Automatic service restarts are switched off for updates. Oracle, Docker, Kubernetes and kernel packages are left out |
| A changed or broken Kubernetes download | Checked against the checksum published with the release, then health-checked, with an automatic way back |
| The ServiceNow login leaks | It is sent only to `https://NAME.service-now.com`, never follows a redirect, and is never shown. The link is one-way: ServiceNow cannot start an action |
| Another website uses an operator's session | Strict same-site cookie, a required request header, and a check of the host name |
| Password guessing | 10 tries per address in 5 minutes, slow password hashing, console on the VPN only |
| Script injection in the page | Text is never inserted as HTML, and the content security policy allows only the site's own files |

## The demo accounts are public on purpose

Their passwords are in the README. They open a read-only page, so there is nothing to protect with a secret. Limits
count per visitor address, so one visitor cannot lock the account for others.

## Kill switch

This stops all actions at once. Monitoring continues.

```bash
sudo touch /etc/sre-agent/disabled
```

Delete the file to allow actions again.

## Known limits

- The runner is `root`, because it controls system services. It is kept small so that it can be read in one sitting.
- Operators share the same rights, and there is no second factor. The VPN is the first barrier.
- The console uses plain HTTP inside the encrypted VPN.
- Kubernetes downloads and their checksums come from the same place, so a break-in at the publisher would not be noticed.
- On the public application, strangers can lock a known account for a while with wrong passwords. Use a separate demo account.
- The audit file is on the same server, so `root` on that server could change it.
- The public viewer cannot reach the internet, but it can reach the server's own SSH port, which is already open to the
  internet. SSH should accept keys only.

## Report a problem

Please open a private security advisory in this repository's **Security** tab.
