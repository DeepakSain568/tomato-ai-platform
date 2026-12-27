#!/usr/bin/env bash
# Single-process gateway with in-process mock providers + in-memory store, then a load test against it.
# Measures gateway overhead on this machine. Usage: loadtest/run_local.sh [rps] [seconds] [mock_latency_ms] [loadtest args...]
set -euo pipefail
cd "$(dirname "$0")/.."
RPS=${1:-200}; DUR=${2:-20}; MOCK_MS=${3:-200}; PORT=${PORT:-18080}
export TOMATO_MOCK_PROVIDERS=openai,anthropic TOMATO_MOCK_LATENCY_MS=$MOCK_MS REDIS_URL=
SHADOW=${SHADOW:-false}; SHADOW_PCT=${SHADOW_PCT:-0}     # e.g. SHADOW=true SHADOW_PCT=50 ... --model gpt-4o-mini
export TOMATO_BOOTSTRAP_TEAMS="[{\"id\":\"team_load\",\"name\":\"load\",\"rpm\":10000000,\"budget_inr\":1000000000,\"api_key\":\"tmt_loadtest\",\"shadow_enabled\":$SHADOW,\"shadow_model\":\"claude-haiku-4-5\",\"shadow_sample_pct\":$SHADOW_PCT}]"
(cd gateway && exec uvicorn app.main:app --port "$PORT" --no-access-log --log-level warning) &
GW=$!
trap 'kill $GW 2>/dev/null' EXIT
for _ in $(seq 1 50); do curl -fsS "localhost:$PORT/healthz" >/dev/null 2>&1 && break; sleep 0.2; done
python loadtest/loadtest.py --base "http://localhost:$PORT" --key tmt_loadtest --rps "$RPS" --duration "$DUR" --warmup 3 \
  --json-out loadtest/last-json.json "${@:4}"