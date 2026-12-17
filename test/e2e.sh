#!/usr/bin/env bash
# End-to-end tests for the ngrok Remote Access function against a real Open WebUI container and a
# real ngrok endpoint on your account's dev domain.
#
#   test/e2e.sh                     all scenarios on the default image
#   test/e2e.sh fresh workers       chosen scenarios
#   IMAGE=ghcr.io/open-webui/open-webui:v0.13.5 test/e2e.sh fresh
#
# Needs Docker and NGROK_AUTHTOKEN (or the ngrok CLI's config). Never prints the authtoken.
# Each scenario removes its container and volume when it finishes, so nothing stays public.
set -uo pipefail
source "$(cd "$(dirname "$0")" && pwd)/lib.sh"
load_authtoken
trap cleanup EXIT

scenario_fresh() {
  echo "== fresh: new instance, admin created on localhost, function imported and enabled"
  start_owui
  local onboarding
  onboarding="$(curl -s "$BASE/api/config" | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("onboarding", False))')"
  expect_eq "fresh instance asks for onboarding" "$onboarding" "True"
  create_admin
  install_function
  set_valves
  expect_eq "function enabled" "$(toggle)" "True"
  local url; url="$(wait_public_url)"
  [ -n "$url" ] && pass "public URL opened: $url" || { fail "no public URL"; docker logs --tail 30 "$NAME"; return; }
  expect_eq "public URL serves Open WebUI" "$(wait_status "$url" 200)" "200"
  expect_eq "WEBUI_URL points at the public URL" "$(webui_url)" "$url"
  if inbox | grep "reachable at $url" >/dev/null; then pass "admin inbox has the URL"; else fail "admin inbox has no URL notification"; fi
  # Open WebUI turns sign-up off itself once the first admin exists, so no warning is expected here.
  if log_has "Sign-up is open"; then fail "warned about sign-up on a fresh instance"; else pass "no sign-up warning (Open WebUI closed sign-up after the admin)"; fi
  if log_has "call stack is not deep enough"; then fail "Open WebUI log handler errors"; else pass "no log handler errors"; fi
}

scenario_workers() {
  echo "== workers: two uvicorn workers; toggles, Valves changes and restarts reach every worker"
  # Open WebUI can fail its very first boot with several workers (they race to set up the empty
  # database), so initialise with one worker, then scale up the way an existing instance would.
  start_owui
  recreate_owui -e UVICORN_WORKERS=2
  create_admin
  install_function
  set_valves
  toggle >/dev/null
  local url; url="$(wait_public_url)"
  expect_eq "public URL opens" "$(wait_status "$url" 200)" "200"
  for round in 1 2 3; do
    toggle >/dev/null
    expect_eq "round $round: disable closes the URL" "$(wait_status "$url" 404 20)" "404"
    toggle >/dev/null
    expect_eq "round $round: enable reopens the URL" "$(wait_status "$url" 200 20)" "200"
  done
  local restarted; restarted="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  restart_owui
  sleep 6
  local pids; pids="$(docker logs --since "$restarted" "$NAME" 2>&1 | sed -n 's/.*ngrok: Open WebUI is reachable.*(pid \([0-9]*\)).*/\1/p' | sort -u | wc -l | tr -d ' ')"
  expect_eq "both workers join the pooled URL after restart" "$pids" "2"
  set_valves '{"TRAFFIC_POLICY": "on_http_request:\n  - actions:\n      - type: deny\n"}'
  sleep 8
  local codes; codes="$(for _ in $(seq 1 10); do http_status "$url"; echo; done | sort -u | tr -d '\n')"
  expect_eq "a Valves change reaches every worker (10 requests)" "$codes" "403"
  toggle >/dev/null
  sleep 8
  codes="$(for _ in $(seq 1 10); do http_status "$url"; echo; done | sort -u | tr -d '\n')"
  expect_eq "disable closes the URL in every worker (10 requests)" "$codes" "404"
  if [ "$codes" != "404" ]; then
    say "response body: $(curl -s -H 'ngrok-skip-browser-warning: 1' "$url/api/config" | grep -oE 'ERR_NGROK_[0-9]+|<title>[^<]*' | sort -u | tr '\n' ' ')"
  fi
}

scenario_admin_loss() {
  echo "== admin-loss: the URL closes when the instance loses its admin, and reopens for a new one"
  start_owui
  create_admin
  install_function
  set_valves
  toggle >/dev/null
  local url; url="$(wait_public_url)"
  expect_eq "public URL opens" "$(wait_status "$url" 200)" "200"
  docker exec "$NAME" python3 -c "
import sqlite3; c = sqlite3.connect('/app/backend/data/webui.db')
c.execute('DELETE FROM auth'); c.execute('DELETE FROM user'); c.commit()"
  expect_eq "URL closes with no admin" "$(wait_status "$url" 404 20)" "404"
  local onboarding
  onboarding="$(curl -s "$BASE/api/config" | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("onboarding", False))')"
  expect_eq "instance is back in onboarding" "$onboarding" "True"
  create_admin
  expect_eq "URL reopens once an admin is created locally" "$(wait_status "$url" 200 20)" "200"
}

scenario_existing_url() {
  echo "== existing-url: a WEBUI_URL the admin set is kept, with a warning"
  start_owui -e WEBUI_URL=https://chat.example.com
  create_admin
  # An existing instance that reopened sign-up in Admin Settings > General.
  api GET /api/v1/auths/admin/config | python3 -I -c 'import json,sys; c=json.load(sys.stdin); c["ENABLE_SIGNUP"]=True; print(json.dumps(c))' \
    | api POST /api/v1/auths/admin/config "$(cat)" >/dev/null
  install_function
  set_valves
  toggle >/dev/null
  local url; url="$(wait_public_url)"
  expect_eq "public URL opens" "$(wait_status "$url" 200)" "200"
  expect_eq "WEBUI_URL unchanged" "$(webui_url)" "https://chat.example.com"
  if log_has "so it was kept"; then pass "warns that WEBUI_URL was kept"; else fail "no WEBUI_URL warning"; fi
  if log_has "Sign-up is open"; then pass "warns that sign-up is open"; else fail "no sign-up warning"; fi
}

scenario_no_auth() {
  echo "== no-auth: with WEBUI_AUTH=False the URL stays closed unless a traffic policy is set"
  start_owui -e WEBUI_AUTH=False
  TOKEN="$(curl -sf -X POST "$BASE/api/v1/auths/signin" -H 'Content-Type: application/json' \
    -d '{"email":"","password":""}' | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["token"])')"
  install_function
  set_valves
  toggle >/dev/null
  sleep 10
  if [ -z "$(public_url)" ] && log_has "login is turned off"; then pass "refuses to open without login"; else fail "opened a URL with login turned off"; fi
  set_valves '{"TRAFFIC_POLICY": "on_http_request:\n  - actions:\n      - type: deny\n"}'
  local url; url="$(wait_public_url)"
  expect_eq "opens once a traffic policy guards it" "$(wait_status "$url" 403)" "403"
}

scenario_offline() {
  echo "== offline: with runtime installs disabled, the function explains how to install ngrok"
  start_owui -e OFFLINE_MODE=true
  create_admin
  install_function
  set_valves
  toggle >/dev/null
  sleep 10
  if log_has "ngrok Python package isn't installed"; then pass "explains the missing package"; else fail "no missing-package message"; fi
  [ -z "$(public_url)" ] && pass "no URL without the package" || fail "unexpected URL"
}

scenario_policies() {
  echo "== policies: the example Traffic Policies in policies/ are accepted by ngrok and behave as described"
  start_owui
  create_admin
  install_function
  set_valves
  toggle >/dev/null
  local url; url="$(wait_public_url)"
  expect_eq "public URL opens" "$(wait_status "$url" 200)" "200"
  local blocked allowed oauth
  blocked="$(sed 's#<YOUR_IP>/32#203.0.113.7/32#' "$HERE/../policies/ip-allowlist.yml")"
  set_valves "$(python3 -I -c 'import json,sys; print(json.dumps({"TRAFFIC_POLICY": sys.argv[1]}))' "$blocked")"
  local code; code="$(wait_status "$url" 403 20)"
  sleep 3  # let a rejected policy reach the log
  if log_has "ERR_NGROK_2263"; then
    # restrict-ips is a paid feature; free accounts (like CI's) can't test it.
    say "SKIP  ip-allowlist.yml needs a paid plan (ERR_NGROK_2263 on this account)"
  else
    expect_eq "ip-allowlist.yml blocks addresses not on the list" "$code" "403"
    # Allow every IPv4 and IPv6 address (the test machine may reach ngrok over either).
    allowed="$(sed 's#- <YOUR_IP>/32#- 0.0.0.0/0\n            - ::/0#' "$HERE/../policies/ip-allowlist.yml" | sed 's/\\n/\n/')"
    set_valves "$(python3 -I -c 'import json,sys; print(json.dumps({"TRAFFIC_POLICY": sys.argv[1]}))' "$allowed")"
    expect_eq "ip-allowlist.yml lets listed addresses in" "$(wait_status "$url" 200 20)" "200"
  fi
  oauth="$(sed "s#<YOUR_EMAIL>#someone@example.com#" "$HERE/../policies/oauth.yml")"
  set_valves "$(python3 -I -c 'import json,sys; print(json.dumps({"TRAFFIC_POLICY": sys.argv[1]}))' "$oauth")"
  expect_eq "oauth.yml sends visitors to sign in first" "$(wait_status "$url" 302 20)" "302"
}

scenario_sleep() {
  echo "== sleep: after the machine sleeps (ngrok drops the endpoint), the URL comes back and toggles stay quick"
  start_owui
  create_admin
  install_function
  set_valves
  toggle >/dev/null
  local url; url="$(wait_public_url)"
  expect_eq "public URL opens" "$(wait_status "$url" 200)" "200"
  # Freeze the whole container, like a laptop lid closing: no heartbeats reach ngrok.
  docker pause "$NAME" >/dev/null
  expect_eq "ngrok drops the endpoint while asleep" "$(wait_status "$url" 404 120)" "404"
  docker unpause "$NAME" >/dev/null
  expect_eq "the URL comes back after waking" "$(wait_status "$url" 200 120)" "200"
  local started=$SECONDS
  toggle >/dev/null
  expect_eq "turning it off still answers quickly" "$([ $((SECONDS - started)) -le 10 ] && echo quick || echo "slow ($((SECONDS - started))s)")" "quick"
  expect_eq "turning it off closes the URL" "$(wait_status "$url" 404 20)" "404"
}

ALL=(fresh workers admin_loss existing_url no_auth offline policies sleep)
SELECTED=("$@")
[ ${#SELECTED[@]} -gt 0 ] || SELECTED=("${ALL[@]}")
echo "Image: $IMAGE"
for s in "${SELECTED[@]}"; do
  "scenario_${s//-/_}"
  cleanup
done
echo
if [ "$FAILURES" -eq 0 ]; then echo "All checks passed."; else echo "$FAILURES check(s) failed."; exit 1; fi
