#!/bin/bash
# Asks for the ServiceNow login, tests it, and saves it only if it works. Run as root on the server.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run this with sudo." >&2; exit 1; }
CONFIG=/etc/sre-agent

echo "Open your ServiceNow in a browser and copy its address. It looks like https://NAME.service-now.com, where NAME is yours."
read -rp "Your ServiceNow address: " instance
instance="https://$(printf %s "$instance" | sed -E 's#^https?://##; s#/.*$##' | tr 'A-Z' 'a-z')"
read -rp "User name: " user
read -rsp "Password (not shown while you type): " password; echo

umask 077
new=$(mktemp "$CONFIG/.servicenow.XXXXXX")
trap 'rm -f "$new"' EXIT
printf 'SERVICENOW_INSTANCE=%s\nSERVICENOW_USER=%s\nSERVICENOW_PASSWORD=%s\n' "$instance" "$user" "$password" > "$new"
if [ -f "$CONFIG/servicenow.env" ]; then       # keep the other settings
  grep -vE '^SERVICENOW_(INSTANCE|USER|PASSWORD|API_KEY)=' "$CONFIG/servicenow.env" >> "$new" || true
fi

echo "Testing the login..."
if ! docker run --rm --network host --read-only --cap-drop ALL --env-file "$new" ai-sre-agent:local python -m sre_agent.servicenow; then
  echo "Nothing was saved. Correct the problem and run this again." >&2
  exit 1
fi
mv "$new" "$CONFIG/servicenow.env"
docker compose --env-file "$CONFIG/compose.env" -f /opt/sre-runner/compose.yml up -d --force-recreate console >/dev/null 2>&1
echo "Connected. New incidents will be copied to ServiceNow."
