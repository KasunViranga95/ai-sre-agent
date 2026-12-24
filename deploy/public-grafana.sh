#!/bin/bash
# Runs a second, separate Grafana with public copies of your dashboards. Your own Grafana is only read. Safe to run again,
# for example after you change a dashboard.
#   sudo GRAFANA_HOST=status.example.com deploy/public-grafana.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run as root." >&2; exit 1; }
: "${GRAFANA_HOST:?Set the public host name}"
cd "$(dirname "$0")"
DIR=/opt/public-links URL=http://172.30.96.1:3001        # the server's address on the sre-public Docker network
install -d -m 755 "$DIR" "$DIR/datasources" "$DIR/providers" "$DIR/dashboards"
for n in token token-dev token-pods; do [ -s "$DIR/$n" ] || (umask 077; openssl rand -hex 16 > "$DIR/$n"); done
PROD=$(cat "$DIR/token") DEV=$(cat "$DIR/token-dev") PODS=$(cat "$DIR/token-pods")
cat > "$DIR/datasources/p.yaml" <<'Y'
apiVersion: 1
datasources: [{name: Prometheus, uid: prom, type: prometheus, access: proxy, url: "http://127.0.0.1:9090", isDefault: true, editable: false}]
Y
cat > "$DIR/providers/p.yaml" <<'Y'
apiVersion: 1
providers: [{name: public, type: file, allowUiUpdates: false, options: {path: /dash}}]
Y
python3 -I public_dashboards.py "${DASHBOARDS:-/var/lib/grafana/dashboards}" "$DIR/dashboards" "$PROD" "$DEV" "$PODS"

# Nothing worth keeping is stored in it, so every run starts fresh.
docker rm -f grafana-public >/dev/null 2>&1 || true
docker volume rm grafana-public >/dev/null 2>&1 || true
docker run -d --name grafana-public --restart unless-stopped --network host --memory 512m --cpus 1 -e GOMEMLIMIT=350MiB \
  --cap-drop ALL --security-opt no-new-privileges \
  -e GF_SERVER_HTTP_ADDR=172.30.96.1 -e GF_SERVER_HTTP_PORT=3001 -e "GF_SERVER_ROOT_URL=https://$GRAFANA_HOST/" \
  -e GF_USERS_ALLOW_SIGN_UP=false -e GF_AUTH_ANONYMOUS_ENABLED=false -e GF_ANALYTICS_REPORTING_ENABLED=false \
  -e GF_ANALYTICS_CHECK_FOR_UPDATES=false -e GF_PLUGINS_PREINSTALL_DISABLED=true -e GF_SECURITY_DISABLE_GRAVATAR=true \
  -v grafana-public:/var/lib/grafana -v "$DIR/datasources:/etc/grafana/provisioning/datasources:ro" \
  -v "$DIR/providers:/etc/grafana/provisioning/dashboards:ro" -v "$DIR/dashboards:/dash:ro" grafana/grafana:13.4.1 >/dev/null
for _ in $(seq 60); do curl -sf "$URL/api/health" >/dev/null && break; sleep 1; done

# Replace Grafana's well-known first password with one that nobody keeps, then share the dashboards.
PASSWORD=$(openssl rand -hex 24)
call() { printf 'user = "admin:%s"\n' "$1" | curl -sf -K - -o /dev/null -H 'Content-Type: application/json' "${@:2}"; }
call admin -X PUT -d "{\"oldPassword\":\"admin\",\"newPassword\":\"$PASSWORD\"}" "$URL/api/user/password"
share() { call "$PASSWORD" -d "{\"accessToken\":\"$2\",\"isEnabled\":true,\"share\":\"public\",\"timeSelectionEnabled\":false,\"annotationsEnabled\":false}" \
  "$URL/api/dashboards/uid/$1/public-dashboards"; }
share public-prod "$PROD"; share public-dev "$DEV"; share public-pods "$PODS"
echo "Ready. Use the value in $DIR/token as TOKEN in the Caddy configuration."
