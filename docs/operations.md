# Operations

![The operator console](img/controls.png)

*Console shown with test data.*

## Install

You need: Docker with Compose 2.30 or later, systemd, k3s, Prometheus and Alertmanager on localhost, a private (VPN) address, and Caddy.

```bash
sudo CONSOLE_ADDRESS=10.0.0.1 PUBLIC_HOST=sre.example.com deploy/install.sh
```

Then add [`deploy/Caddyfile.example`](../deploy/Caddyfile.example) to your Caddy configuration. If Caddy runs in Docker,
connect it to the viewer's network, and do so again whenever that container is recreated:

```bash
docker network connect --ip 172.30.96.3 sre-public YOUR_CADDY_CONTAINER
```

Running `deploy/install.sh` again installs an update and keeps the settings.

## Sign in to the console

Open `http://CONSOLE_ADDRESS:8095` on the VPN. The name is `admin`. Read the first password on the server:

```bash
sudo cat /etc/sre-agent/admin-password.txt
```

## Add public links (optional)

**Grafana.** This starts a second Grafana with read-only copies of your dashboards, and uses 300 to 500 MB of memory. It expects `golden-signals.json`
and `k8s-pods.json` in `/var/lib/grafana/dashboards` (setting `DASHBOARDS`). Run it again after you change them:

```bash
sudo GRAFANA_HOST=status.example.com deploy/public-grafana.sh
```

If you use a firewall, let Caddy's network reach it:

```bash
sudo ufw allow from 172.30.96.0/24 to 172.30.96.1 port 3001 proto tcp
```

**Application.** Publish only dev, and only if it holds sample data: everyone with the demo account can read it. Create that account with the
fewest rights, and set its final password over the VPN, because the public link refuses password changes.

For both, copy the blocks from [`deploy/Caddyfile.example`](../deploy/Caddyfile.example), check the file with `caddy validate`, then reload Caddy.

## Connect Claude (optional)

Create `/etc/sre-agent/claude.env` on the server with one line, `ANTHROPIC_API_KEY=...`. Limit who can read it and restart the console:

```bash
sudo chmod 600 /etc/sre-agent/claude.env && sudo docker compose --env-file /etc/sre-agent/compose.env -f /opt/sre-runner/compose.yml up -d --force-recreate console
```

## Report time zone (optional)

Reports use UTC. To change that, create `/etc/sre-agent/report.env` with a line such as `REPORT_TIMEZONE=Asia/Colombo` and restart the console.

## Connect ServiceNow (optional)

See [ServiceNow](servicenow.md).

## Patching

| What | How |
|---|---|
| Ubuntu | **Patch the server**. It makes a backup first. Only an updated program itself may restart, never Oracle or Kubernetes |
| Grafana and ntfy | **Update monitoring tools** |
| The application | **Release a version** |
| Kubernetes | **Upgrade Kubernetes**. It checks the download, saves the old version and its data, and puts them back if the new one fails |
| Kernel, Docker | By a person, in a planned outage. They need a restart of the server or its containers |
| Oracle | By a person, see below |

Oracle Database Free has no small patches. Each update is a complete new release that replaces the program files, and going back
means restoring. The agent therefore has no button for it:

1. Run **Check database health** and note the version. Compare it with the newest release on Oracle's download page.
2. Read Oracle's installation guide for that release.
3. Run **Prepare a database upgrade**. It backs up and proves that both backups restore.
4. Make a snapshot of the whole server at the hosting provider, and try the update on a copy of it.
5. Run **Stop everything**, install the release as the guide says, then run **Start everything** and **Check database health**.

## Allow releases (optional)

**Release a version** starts a GitHub Actions workflow, which has its own checks. Set `RELEASE_REPO=owner/name` in
`/etc/sre-agent/runner.env`. Put a fine-grained token for that one repository, with only **Actions: read and write**, in
`/etc/sre-agent/github-token`, readable by root only. Then restart `sre-runner`.

"Done" means GitHub accepted the request. Follow the release itself in GitHub Actions.

## Settings for the runner

In `/etc/sre-agent/runner.env`:

| Setting | Default | |
|---|---|---|
| `APP_DEPLOYMENT` | `tasks-app` | Kubernetes deployment |
| `NS_PROD`, `NS_DEV` | `tasks`, `tasks-dev` | Namespaces |
| `DB_UNIT`, `DB_PORT` | `oracle-free.service`, `1539` | Database service and port |
| `BACKUP_UNIT` | `erp-backup` | Backup service and timer |
| `BACKUP_TOOL` | `/usr/local/sbin/erp-backup` | Command that tests a backup with `test prod` or `test dev` |
| `ORACLE_HOME`, `ORACLE_SID` | `/opt/oracle/product/26ai/dbhomeFree`, `FREE` | Oracle installation |
| `DB_SCHEMA` | `TASKS_OWNER` | Owner of the application's tables |
| `PDB_PROD`, `PDB_DEV` | `FREEPDB1`, `DEVPDB` | Databases |

## Look for problems

| Question | Command |
|---|---|
| Is the runner working? | `systemctl status sre-runner` |
| What did it do? | `sudo tail /var/lib/sre-runner/audit.jsonl` |
| Is the console working? | `sudo docker logs --tail 50 sre-console` |
| Is the public site working? | `sudo docker logs --tail 50 sre-viewer` |
| Is the public Grafana working? | `sudo docker logs --tail 50 grafana-public` |
| What was saved before a Kubernetes upgrade? | `sudo ls -l /var/lib/sre-runner/kubernetes-before-upgrade` |

## Remove

If you added the public Grafana, remove it first:

```bash
sudo docker rm -f grafana-public && sudo docker volume rm grafana-public
```

```bash
sudo docker compose --env-file /etc/sre-agent/compose.env -f /opt/sre-runner/compose.yml down
```

```bash
sudo systemctl disable --now sre-runner
```

Then remove the site from Caddy. Settings stay in `/etc/sre-agent`, history in `/var/lib/sre-agent` and `/var/lib/sre-runner`.
