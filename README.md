Tomato AI Platform
Internal LLM platform: OpenAI-compatible gateway with routing, fallbacks, budgets, guardrails,
semantic cache, prompt registry, evals and tracing.
Status
Phase Scope State
1 Gateway: OpenAI-compatible API, SSE streaming, tool calls, OpenAI + Anthropic, routing policies, retries/backoff/jitter, circuit breaker, chaos header, RPM limits, ₹/token budgets, blocked topics (keyword), async trace publish ✅
2 Control plane (FastAPI + Postgres), Redis config projection, admin UI (React), nginx edge, eval hooks ✅
3 PII redaction (phone, email, Aadhaar, PAN, incl. Devanagari digits), hardened blocked-topics policy, JSON-schema validation with one repair retry, PII-scrubbed logs and traces ✅
4 Semantic cache (pgvector), trace worker, dashboard next
5 Prompt registry, eval runner
6 Refund agent, load test, shadow traffic
Architecture (so far)

```
                         http://localhost:8080  (edge: nginx)
             /  -> admin UI (React)    /api -> control plane    /v1 -> gateway
                                            |                        |
 Admin UI --(admin token)--> Control plane --+--> Postgres           |  hot path reads ONLY Redis
                                            |   (source of truth)    |
                                            +--> Redis projection <--+
                                                 team:{id}, apikey:{sha256}, catalog:models,
                                                 config:version   (+ live counters written by gateway:
                                                 spend, tokens, RPM windows, circuit state)
```

Postgres is the source of truth for teams, keys (sha256 only), model catalog/prices and the audit log.
Every admin write goes Postgres → audit log → Redis projection → bump `config:version`.
Each gateway polls `config:version` (one Redis GET every `TOMATO_CONFIG_POLL_S`, default 2 s). On change it drops its
team/key cache and reloads the catalog, so revocations, limit changes, policy changes and new prices apply within
seconds without a deploy or restart.
The gateway never calls Postgres or the control plane. If either is down, it keeps serving with the last projection.
On startup (and via Resync in the UI / `POST /api/admin/resync`) the control plane rebuilds the whole projection
from Postgres, so a Redis flush is recoverable.
`/api/eval/team` and `/api/eval/providers` live on the control plane (behind `TOMATO_EVAL_MODE=true`). The gateway
publishes its provider names to Redis, so the list always matches what `X-Tomato-Chaos` accepts. A key created by
the hook works on the gateway immediately (it is projected before the response returns).
Admin UI
Page What you can do
Overview All teams with policy, RPM, ₹ spend vs budget (this month), tokens, active keys; provider circuit-breaker state; create team (returns its first key once)
Team Edit name, routing policy, RPM per key, ₹ budget, token budget, blocked topics, allowed models, per-route policies (`X-Tomato-Route`), disable team; create keys (optional per-key RPM) and revoke them
Models Catalog editor: provider, ₹ per 1M input/output tokens, quality score, seed latency, enabled
Audit log Every change with actor and before/after diff
Login uses `TOMATO_ADMIN_TOKEN`. Full API keys are shown once at creation and never stored (only sha256 + prefix).
Run

```bash
cp .env.example .env     # set OPENAI_API_KEY, ANTHROPIC_API_KEY, TOMATO_ADMIN_TOKEN
docker compose up --build
open http://localhost:8080           # admin UI
./scripts/smoke.sh http://localhost:8080 <admin-token>   # end-to-end checks
```

No provider keys yet? Add `TOMATO_MOCK_PROVIDERS=openai,anthropic` to `.env`.
UI development with hot reload: `cd admin-ui && npm install && npm run dev` (proxies `/api` to the control plane on :8001).
Set real prices on the Models page before relying on ₹ budgets. The seeded prices and model IDs are placeholders.
Try it

```bash
KEY=$(curl -s -X POST localhost:8080/api/eval/team -H 'content-type: application/json' \
      -d '{"rpm":60,"budget_inr":100,"blocked_topics":["gambling"]}' | jq -r .api_key)

curl localhost:8080/api/eval/providers

curl -i localhost:8080/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H 'X-Tomato-Chaos: fail-provider=openai' -H 'content-type: application/json' \
  -d '{"model":"auto","stream":true,"messages":[{"role":"user","content":"hi"}]}'
```

Works with the standard OpenAI SDK: `OpenAI(base_url="http://localhost:8080/v1", api_key=KEY)`.
Response headers: `X-Tomato-Provider`, `X-Tomato-Model`, `X-Tomato-Fallback`, `X-Tomato-Trace-Id`.
Hot path (gateway)

```
auth (cached key->team) -> RPM limit (Redis INCR) -> PII redaction -> blocked topics -> router (policy)
-> budget reserve (Redis INCRBYFLOAT) -> provider call [chaos, circuit breaker, retry+backoff+jitter, fallback]
-> JSON-schema validation (+1 repair) -> JSON or SSE response -> budget reconcile with provider token counts -> trace event (fire-and-forget XADD)
```

The hot path ends when the response (or final SSE chunk) is written. Trace publishing runs in a
background task with a 250 ms cap; if Redis is slow the event is dropped and counted (`/healthz`).
Guardrails
PII redaction
Runs right after auth and rate limiting, before topic checks, routing, providers, traces and (Phase 4) the cache.
Nothing downstream ever sees the raw request.
Type Matches
Phone Indian mobiles: 10 digits starting 6-9, optional `+91` / `0091` / `91` / `0`, spaces or hyphens (`98765 43210`, `+91-9876543210`, `987 654 3210`)
Email standard addresses
Aadhaar 12 digits as `4-4-4` groups (space or hyphen), or contiguous starting 2-9
PAN `AAAAA9999A`, any case
Applied to every message: user, system, assistant, tool results and tool-call arguments (placeholders keep the JSON valid).
Values become numbered placeholders (`[PHONE_1]`, `[EMAIL_1]`), and the same number always gets the same placeholder in a request,
so the model can still reason about "the customer's phone".
Hindi / Indic text: digits in any script (e.g. `९८७६५४३२१०`) are normalised before matching.
Response header `X-Tomato-PII-Redacted: phone=1,email=1` and trace field `pii` record counts only.
Traces store redacted input/output previews. A logging filter scrubs every log line as a second layer.
Known limits: numbers written as words ("nine eight seven...") and non-Indian phone formats are not detected.
Over-redaction is preferred: a 10-digit order number starting 6-9 is treated as a phone.
Blocked topics
Per-team list (admin UI or `/api/eval/team`). Checked on user/system text, before any provider call (400 `blocked_topic`).
Hardened against cheap bypasses: related terms per topic (`app/pipeline/guardrails/topic_lexicon.py`, English + Hindi/Hinglish,
e.g. gambling → casino, betting, satta, जुआ), case/Unicode folding, leetspeak (`g@mbl1ng`), spaced letters
(`g a m b l i n g`), plurals and -ing forms, whole-word matching (no "alphabet" → "bet"). Paraphrases need a classifier (later).
JSON-schema output validation + one repair
Use the standard OpenAI field: `response_format: {"type":"json_schema","json_schema":{"name":...,"schema":{...}}}`
or `{"type":"json_object"}`.
An invalid schema is rejected up front (400) without calling a provider.
OpenAI receives `response_format` natively. Anthropic gets the schema as a system instruction.
The final message is parsed (tolerating ```json fences and surrounding prose) and validated with `jsonschema`.
If it is invalid, the gateway makes one repair call: the original conversation, the bad answer, and the exact
validation errors. The repair can fall back to another provider.
A valid answer is returned as clean JSON with `X-Tomato-Schema: valid|repaired`. If it is still invalid, the client
gets `422 output_schema_validation_failed`listing the errors.
Both calls are billed:`usage`in the response, the budget and the trace include the repair tokens.
With`stream: true` the response is fetched whole, validated, then replayed as SSE (you cannot validate half a JSON).
Responses that are tool calls skip validation.
Resilience design
Retries: bounded (`TOMATO_MAX_RETRIES`per model), exponential backoff with full jitter, honours`Retry-After`.
Retried: 408/409/429/5xx/529, timeouts, connection errors. Not retried anywhere: 400/413/422 (the request is wrong).
Fallback: next candidate in policy order. For streams a provider only "wins" after its first chunk,
so failures before the first byte fall back invisibly. After bytes are sent, an error event is emitted instead.
Circuit breaker (per provider, shared in Redis): closed → open when failures in a rolling window reach the
threshold; open providers are skipped; after cooldown it is half-open and exactly one probe (SET NX) passes;
probe success closes, failure reopens.
Chaos header: only honoured with `TOMATO_EVAL_MODE=true`; scoped to the request and never recorded by the
circuit breaker, so a test cannot degrade other teams.
Budgets
Reserve-then-reconcile: the estimated cost is reserved atomically before the call; if that exceeds the monthly
budget the request gets `429 budget_exceeded`. After the call, spend is corrected using the provider's reported
`usage`(streaming uses`stream_options.include_usage`for OpenAI and`message_delta` usage for Anthropic).
Prices come from the Models page in the admin UI (see above).
Tests

```bash
cd gateway && pip install -r requirements-dev.txt && pytest -q          # 79 tests
cd control-plane && pip install -r requirements-dev.txt && pytest -q    # 19 tests (incl. control plane -> gateway)
cd admin-ui && npm install && npm run typecheck && npm run smoke         # type check + render/logic checks
./scripts/smoke.sh http://localhost:8080 <admin-token>                   # full stack (also run in CI)
```

Gateway: the real gateway and provider adapters against faked upstream HTTP APIs: OpenAI compatibility,
streaming, tool-call translation, chaos and 5xx fallback, circuit breaker, RPM, budgets, token accounting,
blocked topics, async traces, config reload, PII detection (incl. Devanagari digits, false-positive cases),
no raw PII reaching providers/traces/logs, topic bypass attempts, schema validation/repair/422/streaming.
Control plane: admin auth, validation, key handling, audit diffs, model CRUD, eval hooks, plus integration
tests where admin changes (revoke, disable, RPM, per-key RPM, policy, allowed models, prices, budget, resync)
take effect on a running gateway without a restart.
CI (`.github/workflows/ci.yml`) also brings up the full stack with real Postgres and Redis via Docker
Compose and runs `scripts/smoke.sh`.
