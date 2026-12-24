#!/bin/bash
# Installs or updates the agent. Run as root from the repository root. Safe to run again.
#   sudo CONSOLE_ADDRESS=10.0.0.1 PUBLIC_HOST=sre.example.com deploy/install.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run as root." >&2; exit 1; }
cd "$(dirname "$0")/.."
CONFIG=/etc/sre-agent

id sre-agent >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin sre-agent
install -d -m 750 -o root -g sre-agent "$CONFIG"
install -d -m 750 -o sre-agent -g sre-agent /var/lib/sre-agent
install -d -m 755 -o sre-agent -g sre-agent /var/lib/sre-agent/public

if [ ! -f "$CONFIG/compose.env" ]; then
  : "${CONSOLE_ADDRESS:?Set the private address for the console}" "${PUBLIC_HOST:?Set the public host name}"
  printf 'AGENT_UID=%s\nAGENT_GID=%s\nCONSOLE_ADDRESS=%s\nPUBLIC_HOST=%s\n' \
    "$(id -u sre-agent)" "$(id -g sre-agent)" "$CONSOLE_ADDRESS" "$PUBLIC_HOST" > "$CONFIG/compose.env"
fi

docker build -q -f deploy/Dockerfile --target app -t ai-sre-agent:local . >/dev/null

if [ ! -f "$CONFIG/users.json" ]; then          # first install: make an administrator with a random password
  (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(18))' > "$CONFIG/admin-password.txt")
  docker run --rm -i --network none ai-sre-agent:local python -c \
    'import json, sys; from sre_agent.web import hash_password; print(json.dumps({"admin": hash_password(sys.stdin.read().strip())}))' \
    < "$CONFIG/admin-password.txt" > "$CONFIG/users.json"
  chown root:sre-agent "$CONFIG/users.json"; chmod 640 "$CONFIG/users.json"
fi

install -d -m 755 /opt/sre-runner/sre_agent
install -m 644 sre_agent/__init__.py sre_agent/policy.py /opt/sre-runner/sre_agent/
install -m 755 runner/sre_runner.py /opt/sre-runner/sre_runner.py
install -m 644 deploy/compose.yml /opt/sre-runner/compose.yml
install -m 755 deploy/connect-servicenow.sh /opt/sre-runner/connect-servicenow.sh
install -m 644 deploy/sre-runner.service /etc/systemd/system/sre-runner.service
systemctl daemon-reload
systemctl enable -q sre-runner
systemctl restart sre-runner
docker compose --env-file "$CONFIG/compose.env" -f /opt/sre-runner/compose.yml up -d
echo "Installed. The first administrator password is in $CONFIG/admin-password.txt"
