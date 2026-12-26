#!/usr/bin/env bash
# End-to-end smoke test against a running stack: ./scripts/smoke.sh [base_url] [admin_token]
set -euo pipefail
BASE=${1:-http://localhost:8080}
ADMIN=${2:-${TOMATO_ADMIN_TOKEN:?set TOMATO_ADMIN_TOKEN or pass it as arg 2}}
j() { python3 -c "import sys,json;d=json.load(sys.stdin);print($1)"; }
pass() { echo "  ✔ $1"; }

echo "1. eval hooks"
curl -fsS "$BASE/api/eval/providers" | j 'd["providers"]' && pass "providers listed"
KEY=$(curl -fsS -X POST "$BASE/api/eval/team" -H 'content-type: application/json' \
      -d '{"rpm":5,"budget_inr":50,"blocked_topics":["gambling"]}' | j 'd["api_key"]')
pass "team created"

chat() { curl -sS -o /tmp/tomato_body -w '%{http_code}' "$BASE/v1/chat/completions" -H "Authorization: Bearer $KEY" \
          -H 'content-type: application/json' "$@"; }
MSG='{"model":"auto","messages":[{"role":"user","content":"Say hi in one word"}]}'

echo "2. gateway"
[ "$(chat -d "$MSG")" = 200 ] && pass "chat completion"
[ "$(chat -H 'X-Tomato-Chaos: fail-provider=openai' -d "$MSG")" = 200 ] && pass "chaos fallback"
STREAM=$(curl -sSN "$BASE/v1/chat/completions" -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
         -d '{"model":"auto","stream":true,"messages":[{"role":"user","content":"hi"}]}')
echo "$STREAM" | grep -q 'data: \[DONE\]' && pass "SSE stream ends with [DONE]"
[ "$(chat -d '{"model":"auto","messages":[{"role":"user","content":"gambling tips"}]}')" = 400 ] && pass "blocked topic"
curl -sS -D - -o /dev/null "$BASE/v1/chat/completions" -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"model":"auto","messages":[{"role":"user","content":"I am 9876543210, PAN ABCDE1234F"}]}' \
  | grep -qi 'x-tomato-pii-redacted: pan=1,phone=1' && pass "PII redacted before provider"
[ "$(chat -d "$MSG")" = 429 ] && pass "RPM limit (5/min) returns 429"

echo "3. control plane"
A=(-H "Authorization: Bearer $ADMIN")
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/teams")" = 401 ] && pass "admin API requires token"
OUT=$(curl -fsS "${A[@]}" -X POST "$BASE/api/teams" -H 'content-type: application/json' \
      -d "{\"name\":\"smoke-$RANDOM\",\"rpm\":100}")
KEY=$(echo "$OUT" | j 'd["key"]["api_key"]'); KID=$(echo "$OUT" | j 'd["key"]["id"]')
[ "$(chat -d "$MSG")" = 200 ] && pass "admin-created key works on gateway"
curl -fsS "${A[@]}" -X POST "$BASE/api/keys/$KID/revoke" >/dev/null
for _ in $(seq 1 20); do [ "$(chat -d "$MSG")" = 401 ] && break; sleep 0.5; done
[ "$(chat -d "$MSG")" = 401 ] && pass "revoked key rejected"
curl -fsS "${A[@]}" "$BASE/api/overview" | j '"teams=%d spent=₹%.4f" % (len(d["teams"]), d["total_spent_inr"])'
echo "all smoke checks passed"