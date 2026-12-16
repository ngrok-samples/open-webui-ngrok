#!/usr/bin/env bash
# End-to-end tests for the sidecar (sidecar/). Builds the image locally, runs it next to a real Open WebUI
# container on a private Docker network (as docker compose would), and checks the public URL.
#
#   test/sidecar-e2e.sh                  all scenarios
#   test/sidecar-e2e.sh gate no_auth     chosen scenarios
#
# Needs Docker and NGROK_AUTHTOKEN (or the ngrok CLI's config). Never prints the authtoken.
set -uo pipefail
source "$(cd "$(dirname "$0")" && pwd)/lib.sh"
load_authtoken
NAME="owui-sidecar-e2e"
SIDECAR="$NAME-ngrok"
NET="$NAME-net"
SIDECAR_IMAGE="open-webui-ngrok-sidecar:test"
REPO="$HERE/.."

cleanup_all() {
  show_logs "$SIDECAR"
  stop_container "$SIDECAR" "$(sidecar_url 2>/dev/null)"
  cleanup
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup_all EXIT

# owui_up [docker run args...]: Open WebUI on the private network as "open-webui", port on localhost only
owui_up() {
  cleanup_all
  docker network create "$NET" >/dev/null
  docker run -d --name "$NAME" --network "$NET" --network-alias open-webui \
    -p "127.0.0.1:$LOCAL_PORT:8080" -e WEBUI_SECRET_KEY=e2e-secret \
    -v "$NAME-data:/app/backend/data" "$@" "$IMAGE" >/dev/null
  wait_healthy
}

# sidecar_up [docker run args...]
sidecar_up() {
  stop_container "$SIDECAR" "$(sidecar_url 2>/dev/null)"
  docker run -d --name "$SIDECAR" --network "$NET" -e NGROK_AUTHTOKEN \
    -e UPSTREAM=http://open-webui:8080 -e CHECK_INTERVAL=2 "$@" "$SIDECAR_IMAGE" >/dev/null
}

sidecar_url() { docker logs "$SIDECAR" 2>&1 | sed -n 's/.*Open WebUI is reachable at \(https:[^ ]*\).*/\1/p' | tail -1; }
sidecar_log_has() { docker logs "$SIDECAR" 2>&1 | grep -- "$1" >/dev/null; }
wait_sidecar_url() {
  local url=""
  for _ in $(seq 1 30); do url="$(sidecar_url)"; [ -n "$url" ] && break; sleep 1; done
  echo "$url"
}
wait_sidecar_log() {
  for _ in $(seq 1 30); do sidecar_log_has "$1" && return 0; sleep 1; done
  return 1
}

DEV_URL=""

scenario_gate() {
  echo "== gate: the URL stays closed until the admin is created on localhost"
  owui_up
  sidecar_up
  if wait_sidecar_log "No admin account yet. Create one at http://localhost:3000"; then
    pass "tells you to create the admin on localhost"
  else
    fail "no create-admin message"; docker logs --tail 20 "$SIDECAR"
  fi
  [ -z "$(sidecar_url)" ] && pass "no public URL before the admin exists" || fail "URL opened before the admin existed"
  create_admin
  DEV_URL="$(wait_sidecar_url)"
  [ -n "$DEV_URL" ] && pass "URL opens after the admin is created: $DEV_URL" || { fail "no URL after admin"; return; }
  expect_eq "public URL serves Open WebUI" "$(wait_status "$DEV_URL" 200)" "200"
}

scenario_admin_loss() {
  echo "== admin-loss: the URL closes when the instance loses its admin, and reopens for a new one"
  owui_up
  create_admin
  sidecar_up
  local url; url="$(wait_sidecar_url)"
  expect_eq "public URL opens" "$(wait_status "$url" 200)" "200"
  docker exec "$NAME" python3 -c "
import sqlite3; c = sqlite3.connect('/app/backend/data/webui.db')
c.execute('DELETE FROM auth'); c.execute('DELETE FROM user'); c.commit()"
  expect_eq "URL closes with no admin" "$(wait_status "$url" 404 20)" "404"
  create_admin
  expect_eq "URL reopens once an admin is created locally" "$(wait_status "$url" 200 20)" "200"
}

scenario_compose_settings() {
  echo "== compose-settings: NGROK_DOMAIN and WEBUI_URL from .env line up, as in sidecar/compose.yml"
  [ -n "$DEV_URL" ] || { owui_up; create_admin; sidecar_up; DEV_URL="$(wait_sidecar_url)"; }
  local domain="${DEV_URL#https://}"
  owui_up -e WEBUI_URL="https://$domain"
  sidecar_up -e NGROK_DOMAIN="$domain"
  create_admin
  local url; url="$(wait_sidecar_url)"
  expect_eq "URL is the configured domain" "$url" "https://$domain"
  expect_eq "public URL serves Open WebUI" "$(wait_status "$url" 200)" "200"
  expect_eq "WEBUI_URL matches the public URL" "$(webui_url)" "$url"
  sidecar_log_has "check NGROK_DOMAIN" && fail "warned about a domain mismatch" || pass "no domain mismatch warning"
}

scenario_no_auth() {
  echo "== no-auth: with WEBUI_AUTH=False the URL stays closed unless a traffic policy is set"
  owui_up -e WEBUI_AUTH=False
  sidecar_up
  if wait_sidecar_log "login is turned off"; then pass "refuses to open without login"; else fail "no refusal message"; fi
  [ -z "$(sidecar_url)" ] && pass "no public URL" || fail "URL opened with login turned off"
  # With login off, Open WebUI creates its one user the first time it's opened; until then it reports
  # onboarding and the sidecar keeps waiting. Open it once on localhost, as a user would.
  curl -sf -X POST "$BASE/api/v1/auths/signin" -H 'Content-Type: application/json' -d '{"email":"","password":""}' >/dev/null
  # Docker Desktop shares the home folder but not /tmp, so keep the file inside the repo.
  local tmp="$REPO/.e2e-tmp"; mkdir -p "$tmp"
  printf 'on_http_request:\n  - actions:\n      - type: deny\n' > "$tmp/deny.yml"
  chmod 644 "$tmp/deny.yml"
  sidecar_up -v "$tmp/deny.yml:/policy.yml:ro" -e NGROK_TRAFFIC_POLICY_FILE=/policy.yml
  local url; url="$(wait_sidecar_url)"
  expect_eq "opens behind a traffic policy" "$(wait_status "$url" 403)" "403"
  rm -f "$tmp/deny.yml"; rmdir "$tmp" 2>/dev/null || true
}

scenario_restart() {
  echo "== restart: the sidecar keeps the URL through an Open WebUI restart"
  owui_up
  create_admin
  sidecar_up
  local url; url="$(wait_sidecar_url)"
  expect_eq "public URL opens" "$(wait_status "$url" 200)" "200"
  docker restart "$NAME" >/dev/null
  wait_healthy
  expect_eq "public URL serves Open WebUI after the restart" "$(wait_status "$url" 200 30)" "200"
  expect_eq "the sidecar opened the URL only once" "$(docker logs "$SIDECAR" 2>&1 | grep -c 'reachable at')" "1"
}

echo "Building $SIDECAR_IMAGE"
docker build -q -t "$SIDECAR_IMAGE" "$REPO/sidecar" >/dev/null || { echo "image build failed"; exit 1; }
echo "Checking sidecar/compose.yml"
(cd "$REPO/sidecar" && NGROK_AUTHTOKEN=x NGROK_DOMAIN=example.ngrok-free.dev docker compose -f compose.yml config -q) \
  && pass "compose.yml is valid" || fail "compose.yml is invalid"

ALL=(gate admin_loss compose_settings no_auth restart)
SELECTED=("$@")
[ ${#SELECTED[@]} -gt 0 ] || SELECTED=("${ALL[@]}")
echo "Image: $IMAGE"
for s in "${SELECTED[@]}"; do
  "scenario_${s//-/_}"
  cleanup_all
done
echo
if [ "$FAILURES" -eq 0 ]; then echo "All checks passed."; else echo "$FAILURES check(s) failed."; exit 1; fi
