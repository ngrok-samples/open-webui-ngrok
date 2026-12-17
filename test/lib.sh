# Helpers for the end-to-end tests. Sourced by test/e2e.sh.
# Each scenario starts a fresh Open WebUI container bound to localhost, installs the function through
# the admin API (the same calls the Admin > Functions UI makes), and checks the public URL.

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FUNC_FILE="${FUNC_FILE:-$HERE/../ngrok_remote_access.py}"  # set FUNC_FILE to test another version
FUNC_ID="ngrok_remote_access"
IMAGE="${IMAGE:-ghcr.io/open-webui/open-webui:v0.14.0}"
NAME="${NAME:-owui-ngrok-e2e}"
LOCAL_PORT="${LOCAL_PORT:-3000}"
BASE="http://127.0.0.1:$LOCAL_PORT"
ADMIN_EMAIL="admin@example.com"
ADMIN_PASSWORD="E2e-Passw0rd!$RANDOM"
TOKEN=""
FAILURES=0

load_authtoken() {
  if [ -z "${NGROK_AUTHTOKEN:-}" ]; then
    local cfg="$HOME/Library/Application Support/ngrok/ngrok.yml"
    [ -f "$cfg" ] || cfg="$HOME/.config/ngrok/ngrok.yml"
    [ -f "$cfg" ] && NGROK_AUTHTOKEN="$(awk -F': *' '/^[[:space:]]*authtoken:/ {print $2; exit}' "$cfg" | tr -d "\"' ")"
  fi
  [ -n "${NGROK_AUTHTOKEN:-}" ] || { echo "Set NGROK_AUTHTOKEN or configure the ngrok CLI."; exit 2; }
  export NGROK_AUTHTOKEN
}

say() { printf '  %s\n' "$*"; }
pass() { printf '  PASS  %s\n' "$*"; }
fail() { printf '  FAIL  %s\n' "$*"; FAILURES=$((FAILURES + 1)); }
# show_logs <container> [pattern]: after a failed check, print the container's recent matching log lines
# (the authtoken is masked) so CI output says why, before cleanup removes the container
show_logs() {
  [ "${FAILURES:-0}" -gt "${LOGGED_FAILURES:-0}" ] || return 0
  docker inspect "$1" >/dev/null 2>&1 || return 0
  echo "  --- recent logs from $1 ---"
  docker logs "$1" 2>&1 | grep -iE "${2:-.}" | tail -40 | sed "s/${NGROK_AUTHTOKEN:-x^}/<NGROK_AUTHTOKEN>/g; s/^/    /"
}
expect_eq() { if [ "$2" = "$3" ]; then pass "$1 ($2)"; else fail "$1: expected '$3', got '$2'"; fi; }

# start_owui [extra docker run args...]
start_owui() {
  cleanup
  # Refuse to run against something else on the port: the API calls would reach that instead.
  if curl -s -o /dev/null "$BASE/health"; then
    echo "Something is already listening on $BASE. Stop it, or set LOCAL_PORT to a free port."; exit 2
  fi
  docker run -d --name "$NAME" -p "127.0.0.1:$LOCAL_PORT:8080" \
    -e WEBUI_SECRET_KEY=e2e-secret -v "$NAME-data:/app/backend/data" "$@" "$IMAGE" >/dev/null \
    || { echo "Could not start Open WebUI on port $LOCAL_PORT."; exit 2; }
  wait_healthy
}

wait_healthy() {
  for _ in $(seq 1 150); do
    curl -sf "$BASE/health" >/dev/null 2>&1 && return 0
    sleep 2
  done
  echo "Open WebUI did not become healthy"; docker logs --tail 40 "$NAME"; exit 1
}

restart_owui() { docker restart "$NAME" >/dev/null; wait_healthy; }

# stop_container <name> [url]: stop the way `docker stop` does (SIGTERM, so ngrok endpoints close cleanly),
# then wait until the URL is offline. A killed container's pooled endpoint can linger for a while and answer
# requests meant for the next container.
stop_container() {
  docker inspect "$1" >/dev/null 2>&1 || return 0
  docker stop -t 30 "$1" >/dev/null 2>&1 || true
  docker rm -f "$1" >/dev/null 2>&1 || true
  if [ -n "${2:-}" ]; then wait_status "$2" 404 60 >/dev/null; fi
  return 0
}

# recreate_owui [extra docker run args...]: new container, same data volume (like an upgrade or a config change)
recreate_owui() {
  stop_container "$NAME" "$(public_url)"
  docker run -d --name "$NAME" -p "127.0.0.1:$LOCAL_PORT:8080" \
    -e WEBUI_SECRET_KEY=e2e-secret -v "$NAME-data:/app/backend/data" "$@" "$IMAGE" >/dev/null
  wait_healthy
}

cleanup() {
  show_logs "$NAME" "ngrok"
  LOGGED_FAILURES="${FAILURES:-0}"
  stop_container "$NAME" "$(public_url 2>/dev/null)"
  docker volume rm -f "$NAME-data" >/dev/null 2>&1 || true
}

create_admin() {
  TOKEN="$(curl -sf -X POST "$BASE/api/v1/auths/signup" -H 'Content-Type: application/json' \
    -d "{\"name\":\"E2E Admin\",\"email\":\"$ADMIN_EMAIL\",\"password\":\"$ADMIN_PASSWORD\"}" \
    | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["token"])')"
}

api() { # api METHOD PATH [json-body]
  if [ $# -ge 3 ]; then
    curl -sf -X "$1" "$BASE$2" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d "$3"
  else
    curl -sf -X "$1" "$BASE$2" -H "Authorization: Bearer $TOKEN"
  fi
}

install_function() {
  python3 -I - "$FUNC_FILE" "$FUNC_ID" <<'PY' | api POST /api/v1/functions/create "$(cat)" >/dev/null
import json, sys
print(json.dumps({"id": sys.argv[2], "name": "ngrok Remote Access", "content": open(sys.argv[1]).read(),
                  "meta": {"description": "Stable public URL through ngrok"}}))
PY
}

# set_valves '{"TRAFFIC_POLICY": "..."}'  (the authtoken is always added from the environment)
set_valves() {
  local extra="${1:-}"
  [ -n "$extra" ] || extra='{}'
  python3 -I -c 'import json,os,sys; v=json.loads(sys.argv[1]); v.setdefault("NGROK_AUTHTOKEN", os.environ["NGROK_AUTHTOKEN"]); print(json.dumps(v))' "$extra" \
    | api POST "/api/v1/functions/id/$FUNC_ID/valves/update" "$(cat)" >/dev/null
}

toggle() { api POST "/api/v1/functions/id/$FUNC_ID/toggle" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["is_active"])'; }

public_url() { docker logs "$NAME" 2>&1 | sed -n 's/.*ngrok: Open WebUI is reachable at \(https:[^ ]*\).*/\1/p' | tail -1; }

wait_public_url() {
  local url=""
  for _ in $(seq 1 45); do url="$(public_url)"; [ -n "$url" ] && break; sleep 2; done
  echo "$url"
}

http_status() { curl -s -o /dev/null -w '%{http_code}' -H 'ngrok-skip-browser-warning: 1' "$1/api/config"; }

# wait_status URL CODE [seconds]: poll until the public URL returns CODE
wait_status() {
  local deadline=$((SECONDS + ${3:-30})) code=""
  while [ $SECONDS -lt $deadline ]; do
    code="$(http_status "$1")"; [ "$code" = "$2" ] && break; sleep 1
  done
  echo "$code"
}

webui_url() { api GET /api/v1/auths/admin/config | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("WEBUI_URL") or "")'; }

inbox() { api GET /api/v1/notifications/inbox 2>/dev/null || echo '{}'; }

# grep reads all input (no -q): with pipefail, an early exit would SIGPIPE docker logs and fail the match
log_has() { docker logs "$NAME" 2>&1 | grep -- "$1" >/dev/null; }
