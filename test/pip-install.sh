#!/usr/bin/env bash
# Checks the function on a pip install of Open WebUI (`pip install open-webui` + `open-webui serve`)
# instead of the official image. Runs in a plain python:3.12-slim container so nothing is installed on
# your machine. The first run downloads Open WebUI and its dependencies, which takes several minutes.
#
#   OWUI_VERSION=0.14.0 test/pip-install.sh
set -uo pipefail
source "$(cd "$(dirname "$0")" && pwd)/lib.sh"
load_authtoken
OWUI_VERSION="${OWUI_VERSION:-0.14.0}"
NAME="owui-ngrok-pip"
trap cleanup EXIT

echo "== pip: open-webui==$OWUI_VERSION on python:3.12-slim, served with 'open-webui serve'"
cleanup
docker run -d --name "$NAME" -p "127.0.0.1:$LOCAL_PORT:8080" -e WEBUI_SECRET_KEY=e2e-secret \
  -v "$NAME-data:/root/.cache" python:3.12-slim \
  sh -c "pip install --quiet --root-user-action=ignore open-webui==$OWUI_VERSION && open-webui serve --host 0.0.0.0 --port 8080" >/dev/null
echo "  installing Open WebUI with pip (several minutes)..."
for _ in $(seq 1 450); do
  curl -sf "$BASE/health" >/dev/null 2>&1 && break
  docker ps -q -f name="^$NAME$" | grep -q . || { echo "container exited"; docker logs --tail 40 "$NAME"; exit 1; }
  sleep 2
done
wait_healthy
pass "open-webui serve is up"

create_admin
install_function
set_valves
toggle >/dev/null
url="$(wait_public_url)"
[ -n "$url" ] && pass "public URL opened: $url" || { fail "no public URL"; docker logs --tail 40 "$NAME"; }
[ -n "$url" ] && expect_eq "public URL serves Open WebUI" "$(wait_status "$url" 200)" "200"
[ -n "$url" ] && expect_eq "WEBUI_URL points at the public URL" "$(webui_url)" "$url"

echo
if [ "$FAILURES" -eq 0 ]; then echo "All checks passed."; else echo "$FAILURES check(s) failed."; exit 1; fi
