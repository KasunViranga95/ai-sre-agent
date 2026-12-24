#!/bin/bash
# Runs a second, separate Grafana that shows one public dashboard. Your own Grafana is not touched. Safe to run again.
#   sudo GRAFANA_HOST=status.example.com deploy/public-grafana.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run as root." >&2; exit 1; }
: "${GRAFANA_HOST:?Set the public host name}"
cd "$(dirname "$0")"
DIR=/opt/public-links URL=http://172.30.96.1:3001        # the server's address on the sre-public Docker network
install -d -m 755 "$DIR" "$DIR/datasources" "$DIR/providers" "$DIR/dashboards"
[ -s "$DIR/token" ] || (umask 077; openssl rand -hex 16 > "$DIR/token")
TOKEN=$(cat "$DIR/token")
cat > "$DIR/datasources/p.yaml" <<'Y'
apiVersion: 1
datasources: [{name: Prometheus, uid: prom, type: prometheus, access: proxy, url: "http://127.0.0.1:9090", isDefault: true, editable: false}]
Y
cat > "$DIR/providers/p.yaml" <<'Y'
apiVersion: 1
providers: [{name: public, type: file, allowUiUpdates: false, options: {path: /dash}}]
Y
install -m 644 public-dashboard.json "$DIR/dashboards/public.json"

# Nothing worth keeping is stored in it, so every run starts fresh.
docker rm -f grafana-public >/dev/null 2>&1 || true
docker volume rm grafana-public >/dev/null 2>&1 || true
docker run -d --name grafana-public --restart unless-stopped --network host --memory 512m -e GOMEMLIMIT=350MiB \
  --cap-drop ALL --security-opt no-new-privileges \
  -e GF_SERVER_HTTP_ADDR=172.30.96.1 -e GF_SERVER_HTTP_PORT=3001 -e "GF_SERVER_ROOT_URL=https://$GRAFANA_HOST/" \
  -e GF_USERS_ALLOW_SIGN_UP=false -e GF_AUTH_ANONYMOUS_ENABLED=false -e GF_ANALYTICS_REPORTING_ENABLED=false \
  -e GF_ANALYTICS_CHECK_FOR_UPDATES=false -e GF_PLUGINS_PREINSTALL_DISABLED=true -e GF_SECURITY_DISABLE_GRAVATAR=true \
  -v grafana-public:/var/lib/grafana -v "$DIR/datasources:/etc/grafana/provisioning/datasources:ro" \
  -v "$DIR/providers:/etc/grafana/provisioning/dashboards:ro" -v "$DIR/dashboards:/dash:ro" grafana/grafana:13.4.1 >/dev/null
for _ in $(seq 60); do curl -sf "$URL/api/health" >/dev/null && break; sleep 1; done

# Replace Grafana's well-known first password with one that nobody keeps, then share the dashboard.
PASSWORD=$(openssl rand -hex 24)
call() { printf 'user = "admin:%s"\n' "$1" | curl -sf -K - -o /dev/null -H 'Content-Type: application/json' "${@:2}"; }
call admin -X PUT -d "{\"oldPassword\":\"admin\",\"newPassword\":\"$PASSWORD\"}" "$URL/api/user/password"
call "$PASSWORD" -d "{\"accessToken\":\"$TOKEN\",\"isEnabled\":true,\"share\":\"public\",\"timeSelectionEnabled\":false,\"annotationsEnabled\":false}" \
  "$URL/api/dashboards/uid/public-status/public-dashboards"
echo "Ready. Use the value in $DIR/token as TOKEN in the Caddy configuration."
