#!/usr/bin/env bash
# End-to-end test for ollama/: runs ollama/compose.yml for real (Ollama plus the ngrok agent), checks that
# the URL turns away requests without the API key, and that Open WebUI and OpenAI-style clients can use a
# model through it.
#
#   test/ollama-e2e.sh
#
# Needs Docker and NGROK_AUTHTOKEN (or the ngrok CLI's config). Pulls a small model (smollm2:135m, about
# 270 MB) into the test's own volume, which is removed afterwards. Never prints the authtoken or the key.
set -uo pipefail
source "$(cd "$(dirname "$0")" && pwd)/lib.sh"
load_authtoken
NAME="owui-ollama-e2e"
PROJECT="owui-ollama-e2e"
MODEL="${OLLAMA_TEST_MODEL:-smollm2:135m}"
OLLAMA_API_KEY="$(python3 -I -c 'import secrets; print(secrets.token_hex(32))')"
NGROK_URL=""
export OLLAMA_API_KEY NGROK_URL

compose() { docker compose -p "$PROJECT" -f "$HERE/../ollama/compose.yml" "$@"; }

cleanup_all() {
  show_logs "$PROJECT-ngrok-1"
  cleanup
  compose down --volumes >/dev/null 2>&1 || true
}
trap cleanup_all EXIT

ollama_url() { compose logs ngrok 2>/dev/null | sed -n 's/.*url=\(https:[^ ]*\).*/\1/p' | tail -1; }
status() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
contains() { grep -F -- "$2" <<<"$1" >/dev/null; }

echo "Image: $IMAGE"
echo "== ollama: Ollama behind ngrok with an API key, used from Open WebUI and an OpenAI-style client"
cleanup_all
compose up -d --quiet-pull >/dev/null 2>&1 || { echo "docker compose up failed"; compose logs; exit 1; }

url=""
for _ in $(seq 1 30); do url="$(ollama_url)"; [ -n "$url" ] && break; sleep 2; done
if [ -n "$url" ]; then pass "ngrok URL opened: $url"; else fail "no ngrok URL"; exit 1; fi
compose exec -T ollama ollama pull "$MODEL" >/dev/null 2>&1 || fail "could not pull $MODEL"

expect_eq "a request without the key is turned away" "$(status "$url/api/version")" "401"
expect_eq "a wrong key is turned away" "$(status -H 'Authorization: Bearer wrong' "$url/api/version")" "401"
expect_eq "the key gets through to Ollama" \
  "$(status -H "Authorization: Bearer $OLLAMA_API_KEY" "$url/api/version")" "200"
if contains "$(curl -s -H "Authorization: Bearer $OLLAMA_API_KEY" "$url/v1/models")" "$MODEL"; then
  pass "OpenAI-compatible /v1/models lists $MODEL"
else
  fail "OpenAI-compatible /v1/models doesn't list $MODEL"
fi

# Open WebUI on "another machine": its own container, connected only through the ngrok URL and the key,
# the same settings Admin Settings > Connections saves.
start_owui
create_admin
python3 -I -c 'import json,os,sys; print(json.dumps({"ENABLE_OLLAMA_API": True, "OLLAMA_BASE_URLS": [sys.argv[1]],
  "OLLAMA_API_CONFIGS": {"0": {"key": os.environ["OLLAMA_API_KEY"]}}}))' "$url" \
  | api POST /ollama/config/update "$(cat)" >/dev/null || fail "could not save the Ollama connection"
if contains "$(api GET /ollama/api/tags)" "$MODEL"; then
  pass "Open WebUI lists $MODEL through the ngrok URL"
else
  fail "Open WebUI doesn't list $MODEL through the ngrok URL"
fi
api GET /api/models >/dev/null
reply="$(api POST /api/chat/completions "{\"model\": \"$MODEL\", \"stream\": false, \"max_tokens\": 16,
  \"messages\": [{\"role\": \"user\", \"content\": \"Say hello.\"}]}" \
  | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["choices"][0]["message"]["content"].strip())' 2>/dev/null)"
if [ -n "$reply" ]; then pass "Open WebUI chats with $MODEL through the ngrok URL"; else fail "no chat reply through the ngrok URL"; fi

echo
if [ "$FAILURES" -eq 0 ]; then echo "All checks passed."; else echo "$FAILURES check(s) failed."; exit 1; fi
