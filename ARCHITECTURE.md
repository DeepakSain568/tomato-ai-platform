# Tomato AI Platform — Architecture

Companion to `PROJECT_CONTEXT.md` (status, file map) and `README.md` (setup). This file explains **how the
pieces fit together and why**.

## 1. System overview

```mermaid
flowchart LR
  subgraph Clients
    TA[Team apps / SDKs<br/>OpenAI-compatible]
    RA[refund-agent<br/>internal :8090]
    UI[Admin UI<br/>React/Vite]
  end
  subgraph Edge["edge (nginx) :8080"]
    N[/ /v1/* → gateway<br/>/api/* → control-plane<br/>/ → static UI /]
  end
  GW[gateway<br/>FastAPI]
  CP[control-plane<br/>FastAPI + eval runner]
  TW[trace-worker xN]
  R[(Redis 7)]
  PG[(Postgres 16<br/>+ pgvector)]
  OAI[OpenAI]
  ANT[Anthropic]

  TA --> N
  UI --> N
  CP -->|/api/agent/* admin token| RA
  RA -->|model calls, team key| GW
  N -->|/v1| GW
  N -->|/api| CP
  GW <-->|runtime state, config projection| R
  GW -->|semantic cache| PG
  GW --> OAI
  GW --> ANT
  GW -->|XADD tomato:traces| R
  CP -->|source of truth| PG
  CP -->|project config, bump config:version| R
  CP -->|eval calls| GW
  TW -->|XREADGROUP| R
  TW -->|INSERT traces| PG
```

**Planes**

- **Data plane — gateway.** Hot path for every LLM call. Reads only Redis (plus pgvector for the semantic cache); never queries the control-plane DB for auth or config.
- **Control plane.** Owns configuration in Postgres, writes a read-optimised projection into Redis, runs evals, serves admin and observability APIs.
- **Async telemetry.** The gateway appends traces to a Redis stream; trace-workers persist them. Postgres outages never block LLM traffic.

## 2. Components

| Component     | Responsibility                                                                                                                              | Key modules                                                                                                     |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| gateway       | Auth, limits, guardrails, cache, routing, budgets, provider adapters, SSE, tracing, shadow                                                  | `api/chat.py`, `pipeline/*`, `routing/*`, `providers/*`, `cache/*`, `prompts.py`, `shadow.py`, `config_sync.py` |
| control-plane | Teams/keys/models/audit, prompt registry, evals, traces/stats/shadow reports, Redis projection                                              | `service.py`, `projection.py`, `prompts.py`, `evals.py`, `api/*`, `repo/{memory,postgres}.py`                   |
| trace-worker  | Redis stream → Postgres, retention, DLQ, heartbeat                                                                                          | `trace_worker.py`, `traces.py`                                                                                  |
| admin-ui      | Admin console                                                                                                                               | `src/pages/*`, `src/api.ts`                                                                                     |
| edge          | **Single entry point**; SSE-safe proxy (`proxy_buffering off`, 300 s timeouts); Swagger at `/api/docs`, `/v1/docs`                          | `admin-ui/nginx.conf`                                                                                           |
| refund-agent  | Reference consumer: tool-calling agent with code-enforced business rules. No public port: the admin UI reaches it through the control plane | `apps/refund-agent/agent/*`, `control-plane/control_plane/api/agent.py`, `admin-ui/src/pages/RefundAgent.tsx`   |

## 3. Gateway request lifecycle

```mermaid
sequenceDiagram
  autonumber
  participant C as Client
  participant G as Gateway
  participant R as Redis
  participant V as pgvector
  participant P as Provider
  C->>G: POST /v1/chat/completions (Bearer key)
  G->>R: apikey:{hash} / team:{id} (in-process cached)
  G->>R: prompt:{team}:{name} (if prompt referenced) → render
  G->>R: INCR rl:{key_hash}:{window}
  Note over G: PII redaction — only redacted text from here on
  Note over G: Blocked-topic check (reject, no provider call)
  G->>R: exact cache cache:x:{team}:{sha}
  G->>V: semantic lookup (hard timeout, fail-open)
  Note over G: Router: candidates by policy + latency stats, skip OPEN breakers
  G->>R: INCRBYFLOAT spend:{team}:{month} (reserve est. ₹)
  G->>P: call (bounded retries, exp. backoff + jitter, fallback to next candidate)
  P-->>G: response / first chunk
  G-->>C: JSON (+ schema validate/repair) or SSE stream
  G->>R: reconcile spend, tokens, latency, breaker counters
  G->>R: XADD tomato:traces
  G--)P: optional background shadow call (redacted, non-stream)
```

Ordering rules that matter:

- **Prompt render → PII redaction.** Variables injected by the registry are redacted too.
- **Redaction before cache, providers, traces and shadow.** None of them ever see raw PII.
- **Cache before routing and budget.** A hit costs nothing and needs no reservation.
- **Budget is reserved before the call and reconciled after it.** Concurrent requests can't overspend (atomic `INCRBYFLOAT`; reject and undo if over).
- **Streaming commits on the first chunk.** Fallback is possible only before the first chunk; after that, errors end the stream. Requests that need schema validation are always fetched whole.

## 4. Resilience

```mermaid
stateDiagram-v2
  [*] --> CLOSED
  CLOSED --> OPEN: failures ≥ TOMATO_CB_THRESHOLD in TOMATO_CB_WINDOW_S
  OPEN --> HALF_OPEN: TOMATO_CB_COOLDOWN_S elapsed
  HALF_OPEN --> CLOSED: single probe (SET NX) succeeds
  HALF_OPEN --> OPEN: probe fails
```

- Breaker state is per provider and shared across gateway replicas (`cb:{provider}:*` in Redis).
- Retries: `TOMATO_MAX_RETRIES`, backoff `TOMATO_BACKOFF_BASE_S`…`TOMATO_BACKOFF_CAP_S` with jitter; only on retryable errors.
- Timeouts: `TOMATO_REQUEST_TIMEOUT_S`, plus `TOMATO_FIRST_CHUNK_TIMEOUT_S` for streams.
- Routing policies: `cheapest`, `fastest` (uses `lat:{model}` stats), `best_quality`; per-team default with per-route overrides. Requesting a known model puts it first and uses the policy order for fallbacks; `auto` uses the policy order only.
- Chaos injection (`X-Tomato-Chaos`) exists only when `TOMATO_EVAL_MODE=true`, for testing.

## 5. Configuration propagation

```mermaid
sequenceDiagram
  participant A as Admin UI
  participant CP as Control plane
  participant PG as Postgres
  participant R as Redis
  participant G as Gateway (each replica)
  A->>CP: PATCH /api/teams/{id} (Bearer admin token)
  CP->>PG: update + audit_log
  CP->>R: SET team:{id}, apikey:{hash}, prompt:*, catalog:models
  CP->>R: bump config:version
  loop every TOMATO_CONFIG_POLL_S (default 2 s)
    G->>R: GET config:version
    G->>G: if changed → drop team/key/prompt caches, reload catalog
  end
```

- Postgres is the source of truth. Redis holds a projection that can be rebuilt (`POST /api/admin/resync`).
- Key revocation, limit changes and prompt label moves take effect within one poll interval, with no restart.

## 6. Observability pipeline

- The gateway `XADD`s a trace per request to `tomato:traces` (capped at about 100k entries). It never waits on Postgres.
- trace-worker: consumer group, **at-least-once** delivery, ACK after commit, idempotent insert (`ON CONFLICT (trace_id) DO NOTHING`), reclaims stale pending entries (`XAUTOCLAIM`), sends bad messages to `tomato:traces:dlq`, deletes traces older than `TOMATO_TRACE_RETENTION_DAYS` hourly, and writes a heartbeat to `tomato:trace_worker:heartbeat`.
- Traces carry `source` (normal / eval / shadow), prompt name/version and `shadow_of`. Dashboard stats exclude shadow traces.
- Logs go through `telemetry/log_redaction.py`. Response headers `X-Tomato-*` give per-request provenance (provider, model, route, fallback, cost ₹, cache, PII, schema, prompt, trace id).

## 7. Response cache

- Opt-in per team; entries never cross teams. Two tiers: exact (Redis `cache:x:*`) and semantic (pgvector, `hashing` or `openai` embedder).
- Only the **last user message** is matched semantically. Everything else (system prompt, history, model, policy, params, `response_format`, team cache epoch) must match exactly. Numbers and IDs must match exactly.
- Not cached: tool calls or tool turns, `n>1`, logprobs, non-text content, truncated answers.
- Fail-open: a lookup slower than `TOMATO_CACHE_LOOKUP_TIMEOUT_MS` or any error counts as a miss. Clients can send `X-Tomato-Cache: bypass|refresh`. Admins can purge per team (bumps the epoch).

## 8. Prompt registry & evals

```mermaid
flowchart LR
  V1[Create version<br/>immutable] --> L{Label}
  L -->|staging| S[staging]
  S --> E[Eval run on dataset<br/>via real gateway]
  E -->|completed + passes| P[move 'production' label]
  E -->|fails| X[blocked unless force]
  P --> G[Gateway resolves label → version<br/>within one config poll]
```

- Apps reference prompts by name + label. The gateway resolves the label, renders by literal substitution, then redacts.
- Eval runner (inside the control plane): creates a **temporary team API key**, calls the gateway (cache bypassed, `X-Tomato-Eval-Run`/source=eval, billed to the team), scores checks (deterministic and LLM-judged), stores `eval_results`, then **revokes the key** on success, failure, cancel or shutdown.
- Shutdown sets the run to `failed` ("interrupted: control plane shutting down"); a user cancel sets it to `cancelled`. `GET /api/evals/compare` diffs two runs.

## 9. Shadow traffic

- Per team: candidate model + sample rate. After the primary response is built, a background task replays the **redacted** request to the candidate. It is non-streaming, with no fallback and no chaos, and never affects client latency or the response.
- Skipped for tools, `n>1`, ineligible requests, insufficient budget (it reserves real ₹) or when `TOMATO_SHADOW_MAX_INFLIGHT` is reached.
- Emits a `source=shadow` trace linked by `shadow_of`, with text similarity, exact match and JSON equality. Results are viewed on the Shadow page and in `GET /api/shadow`.

## 10. Refund agent (reference app)

```mermaid
sequenceDiagram
  participant U as Customer
  participant A as refund-agent
  participant G as Gateway
  participant T as Tools (code)
  U->>A: POST /chat
  loop ≤ 6 model calls
    A->>G: chat.completions (prompt: refund-agent@production, tools)
    G-->>A: tool_call / answer
    A->>T: lookup_order / issue_refund / create_ticket
    T-->>A: result (rules enforced here)
  end
  A-->>U: reply (or safe escalation on limit/gateway failure)
```

Rules enforced in code: order belongs to the customer, delivered status, within 30 days, 0 < amount ≤ remaining refundable, idempotent per conversation+order, > ₹2,000 → human-approval ticket, ₹5,000/day auto-refund cap. The demo trusts `customer_id` from the body; **production must take it from the authenticated identity**.

## 11. Security model

- **Single entry point:** only edge (8080) is published. The refund agent has no published port and is reached only through `/api/agent/*`, which checks the admin token and forwards just five fixed calls (no generic proxy). Port 8001 is for `npm run dev` only, so remove it in production.
- **Swagger** (`/api/docs`, `/v1/docs`) exposes the schema to anyone who can reach edge, but every call still needs a token. Turn it off with `TOMATO_API_DOCS=false`.
- **Admin API:** `Authorization: Bearer <TOMATO_ADMIN_TOKEN>`, constant-time compare, all mutations audited.
- **Team API keys:** only hashes are stored (Postgres + `apikey:{hash}`); revocation propagates via `config:version`.
- **PII:** redacted before any persistence or provider call; logs are redacted too.
- **Test hooks** (`/api/eval/*`, chaos header) are enabled only by `TOMATO_EVAL_MODE` and must be off in production.
- **Edge** puts the UI and APIs on one origin; CORS is only for `npm run dev` (`TOMATO_CORS_ORIGINS`).

## 12. Data stores

| Store    | Data                                                                                                                                                                                                              | Notes                                                                           |
| -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| Postgres | teams, api_keys, models, audit_log, traces, prompts, prompt_versions, prompt_labels, eval_datasets, eval_runs, eval_results, cache vectors                                                                        | source of truth; traces use time indexes + retention cleanup                    |
| Redis    | `team:*`, `apikey:*`, `prompt:*`, `catalog:models`, `config:version`, `tomato:providers`, `rl:*`, `spend:*`, `tokens:*`, `cb:*`, `lat:*`, `cache:x:*`, `tomato:traces` (+`:dlq`), `tomato:trace_worker:heartbeat` | rebuildable projection + counters; gateway falls back to `MemoryStore` in tests |

## 13. Failure modes

| Failure                  | Effect                                                                                                         |
| ------------------------ | -------------------------------------------------------------------------------------------------------------- |
| Provider errors/timeouts | retry → fallback model/provider → breaker opens; client sees `X-Tomato-Fallback`                               |
| Postgres down            | gateway keeps serving (Redis-only hot path); semantic cache misses; traces queue in stream; admin API degraded |
| Redis down               | gateway can't authenticate/limit → requests fail (hard dependency; not yet tested on a live stack)             |
| trace-worker down        | traces accumulate in stream (capped); resumed with no loss up to cap                                           |
| Cache slow               | timeout → miss (fail-open)                                                                                     |
| Budget exhausted         | request rejected before provider call; shadow skipped                                                          |

## 14. Scaling

- The gateway is stateless (all shared state in Redis), so you can scale replicas horizontally. Measured overhead in the local test was about 1 ms CPU/request non-stream and about 3 ms stream (1 vCPU, mock providers, in-memory store). Re-measure on real infrastructure.
- trace-worker: `docker compose up --scale trace-worker=N` (consumer group).
- Control plane: off the hot path; the eval runner is the only heavy work.

## 15. Detailed reference

Moved here from the old README so the README can stay short.

### 15.1 Guardrails

#### PII redaction

Runs right after auth and rate limiting, **before** topic checks, the cache, routing, providers and traces.
Nothing downstream ever sees the raw request.

| Type    | Matches                                                                                                                                           |
| ------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| Phone   | Indian mobiles: 10 digits starting 6-9, optional `+91` / `0091` / `91` / `0`, spaces or hyphens (`98765 43210`, `+91-9876543210`, `987 654 3210`) |
| Email   | standard addresses                                                                                                                                |
| Aadhaar | 12 digits as `4-4-4` groups (space or hyphen), or contiguous starting 2-9                                                                         |
| PAN     | `AAAAA9999A`, any case                                                                                                                            |

- Applied to **every** message: user, system, assistant, tool results and tool-call arguments (placeholders keep the JSON valid).
- Values become numbered placeholders (`[PHONE_1]`, `[EMAIL_1]`), and the same number always gets the same placeholder in a request,
  so the model can still reason about "the customer's phone".
- **Hindi / Indic text:** digits in any script (e.g. `९८७६५४३२१०`) are normalised before matching.
- Response header `X-Tomato-PII-Redacted: phone=1,email=1` and trace field `pii` record counts only.
- Traces store redacted input/output previews. A logging filter scrubs every log line as a second layer.
- Known limits: numbers written as words ("nine eight seven...") and non-Indian phone formats are not detected.
  Over-redaction is preferred: a 10-digit order number starting 6-9 is treated as a phone.

#### Blocked topics

Per-team list (admin UI or `/api/eval/team`). Checked on user/system text, before any provider call (400 `blocked_topic`).
Hardened against cheap bypasses: related terms per topic (`app/pipeline/guardrails/topic_lexicon.py`, English + Hindi/Hinglish,
e.g. gambling → casino, betting, satta, जुआ), case/Unicode folding, leetspeak (`g@mbl1ng`), spaced letters
(`g a m b l i n g`), plurals and -ing forms, whole-word matching (no "alphabet" → "bet"). Paraphrases need a classifier (later).

#### JSON-schema output validation + one repair

Use the standard OpenAI field: `response_format: {"type":"json_schema","json_schema":{"name":...,"schema":{...}}}`
or `{"type":"json_object"}`.

1. An invalid schema is rejected up front (400) without calling a provider.
2. OpenAI receives `response_format` natively. Anthropic gets the schema as a system instruction.
3. The final message is parsed (tolerating ```json fences and surrounding prose) and validated with `jsonschema`.
4. If it is invalid, the gateway makes **one** repair call: the original conversation, the bad answer, and the exact
   validation errors. The repair can fall back to another provider.
5. A valid answer is returned as clean JSON with `X-Tomato-Schema: valid|repaired`. If it is still invalid, the client
   gets `422 output_schema_validation_failed` listing the errors.
6. Both calls are billed: `usage` in the response, the budget and the trace include the repair tokens.
7. With `stream: true` the response is fetched whole, validated, then replayed as SSE (you cannot validate half a JSON).
   Responses that are tool calls skip validation.

### 15.2 Retry and fallback details

- **Retries:** bounded (`TOMATO_MAX_RETRIES` per model), exponential backoff with full jitter, honours `Retry-After`.
  Retried: 408/409/429/5xx/529, timeouts, connection errors. Not retried anywhere: 400/413/422 (the request is wrong).
- **Fallback:** next candidate in policy order. For streams a provider only "wins" after its first chunk,
  so failures before the first byte fall back invisibly. After bytes are sent, an error event is emitted instead.
- **Circuit breaker (per provider, shared in Redis):** closed → open when failures in a rolling window reach the
  threshold; open providers are skipped; after cooldown it is half-open and exactly one probe (SET NX) passes;
  probe success closes, failure reopens.
- **Chaos header:** only honoured with `TOMATO_EVAL_MODE=true`; scoped to the request and never recorded by the
  circuit breaker, so a test cannot degrade other teams.

### 15.3 Budgets

Reserve-then-reconcile: the estimated cost is reserved atomically before the call; if that exceeds the monthly
budget the request gets `429 budget_exceeded`. After the call, spend is corrected using the provider's reported
`usage` (streaming uses `stream_options.include_usage` for OpenAI and `message_delta` usage for Anthropic).

### 15.4 Admin UI pages

| Page      | What you can do                                                                                                                                                                                                                                                                                                           |
| --------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Dashboard | Requests, error rate, latency p50/p95/p99, gateway overhead, ₹ spend, cache hit rate and ₹ saved; charts per time bucket; breakdown by model, team and outcome (click through to traces); trace-worker health. Window 1h / 24h / 7d, filter by team                                                                       |
| Traces    | Every request: status, model, latency, tokens, ₹, cache, source (api / eval / shadow), prompt version; filter by team / status / cache / source / prompt / provider / model; open one to see routing, failed attempts, PII counts, schema result, redacted previews, and for shadow calls the comparison with the primary |
| Prompts   | Per team: create prompts, add versions (messages editor with `{{variables}}`, default model, params, response format, change note), preview rendering, move labels (production needs a completed eval or an explicit override), latest eval result per version                                                            |
| Evals     | Datasets (JSON cases with checks), start a run (prompt version × dataset, optional model override, concurrency), live run progress with per-case checks, outputs and trace links, cancel, compare two runs                                                                                                                |
| Shadow    | Teams mirroring traffic, and primary vs shadow per model pair: samples, errors, similarity, exact/JSON match, latency, cost                                                                                                                                                                                               |
| Overview  | All teams with policy, RPM, ₹ spend vs budget (this month), tokens, active keys; provider circuit-breaker state; create team (returns its first key once)                                                                                                                                                                 |
| Team      | Shadow traffic (model, sample %); response cache (enable, lifetime, similarity threshold, purge); edit name, routing policy, RPM per key, ₹ budget, token budget, blocked topics, allowed models, per-route policies (`X-Tomato-Route`), disable team; create keys (optional per-key RPM) and revoke them                 |
| Models    | Catalog editor: provider, ₹ per 1M input/output tokens, quality score, seed latency, enabled                                                                                                                                                                                                                              |
| Audit log | Every change with actor and before/after diff                                                                                                                                                                                                                                                                             |

Login uses `TOMATO_ADMIN_TOKEN`. Full API keys are shown once at creation and never stored (only sha256 + prefix).

### 15.5 Response headers

Response: `X-Tomato-Trace-Id`, `-Provider`, `-Model`, `-Route`, `-Fallback`, `-Cost-Inr`, `-Cache`, `-Cache-Type`, `-Cache-Similarity`, `-PII-Redacted`, `-Schema`, `-Prompt`, `-Source`, plus `Server-Timing: provider;dur=…, gateway;dur=…` on non-streaming responses.
Request: `X-Tomato-Route` (per-route policy), `X-Tomato-Cache: bypass|refresh`, `X-Tomato-Chaos` (eval mode only).

### 15.6 Load test

`loadtest/loadtest.py` is **open-loop** (requests are scheduled at a fixed rate, so a slow gateway shows up as
latency instead of silently lowering the load) and reads gateway overhead per request from the
`Server-Timing: provider;dur=…, gateway;dur=…` header that the gateway now returns on non-streaming responses.
Client-side saturation is reported (`skipped_client_saturated`), never hidden.

```bash
loadtest/run_local.sh 100 20 200                       # gateway + mock providers (200 ms) + test, one command
python loadtest/loadtest.py --base http://localhost:8080 --key <team key> --rps 200 --duration 60 [--stream]
  [--max-p95-overhead-ms 25 --max-error-rate 0]        # exit 1 when a gate fails (used in CI)
```

Measured in the build sandbox: **1 vCPU shared by the load generator and the gateway**, single uvicorn worker,
in-memory store (no Redis round trips), mock providers at 200 ms:

| Run                          | Result                                                                              | Gateway overhead p50 / p95 / p99                     | End-to-end p95 |
| ---------------------------- | ----------------------------------------------------------------------------------- | ---------------------------------------------------- | -------------- |
| 30 rps, 8 s                  | 240/240 OK                                                                          | 0.5 / 1.0 / 1.7 ms                                   | 205 ms         |
| 100 rps, 10 s                | 1000/1000 OK                                                                        | 0.4 / 1.0 / 1.5 ms                                   | 204 ms         |
| 150 rps, 10 s                | 1500/1500 OK                                                                        | 0.4 / 0.8 / 1.1 ms                                   | 204 ms         |
| 100 rps + shadow 50 %        | 1000/1000 OK                                                                        | 0.4 / 1.0 / 1.6 ms                                   | 205 ms         |
| 50 rps streaming (20 chunks) | 500/500 OK                                                                          | TTFB p50 12.8 ms (mock's first chunk comes at 10 ms) | 227 ms         |
| 200 rps                      | **not valid**: the load generator used the only CPU (requests skipped and reported) |                                                      |                |

CPU per request on the gateway was ~1.0 ms (non-streaming) and ~3.0 ms (streaming, 20 chunks); the load generator
used 2–3× more. These numbers exclude Redis: in compose each request also makes several Redis calls (auth, RPM,
budget, circuit breaker, cache). Measure your own deployment with the load generator on a separate machine.

### 15.7 Test coverage

- **Gateway:** the real gateway and provider adapters against faked upstream HTTP APIs: OpenAI compatibility,
  streaming, tool-call translation, chaos and 5xx fallback, circuit breaker, RPM, budgets, token accounting,
  blocked topics, async traces, config reload, PII detection (incl. Devanagari digits, false-positive cases),
  no raw PII reaching providers/traces/logs, topic bypass attempts, schema validation/repair/422/streaming,
  response cache (exact/semantic hits, number guard, team/context/param scoping, bypass/refresh, epoch purge,
  stream store + SSE replay, tools never cached, free hits, fail-open on embedder errors and slow index).
- **Control plane:** admin auth, validation, key handling, audit diffs, model CRUD, eval hooks, plus integration
  tests where admin changes (revoke, disable, RPM, per-key RPM, policy, allowed models, prices, budget, resync)
  take effect on a running gateway without a restart. Phase 4: cache settings and purge reaching the gateway,
  gateway -> stream -> worker -> traces/stats API, worker idempotency, dead-lettering, no ACK on DB failure,
  retention, pipeline heartbeat, percentile maths. Phase 5: prompt CRUD/validation, label moves reaching the
  gateway, promotion gate, renderer parity with the gateway, eval runs through the real gateway (all check types incl.
  LLM judge and expected-400 cases), eval key revoked after the run, 429 retry, gateway-down errors, cancel,
  restart recovery, run comparison. Phase 6: shadow settings validation, shadow traces through the worker, shadow
  report, stats excluding shadow.
- **Gateway (Phase 5/6):** prompt resolution by label/version/latest, team scoping, caller overrides, literal
  substitution, PII in variables, label move after config change; shadow mirroring (non-stream and stream), no
  effect on the response, ineligible requests, failures, capacity cap, budget skip; Server-Timing and cost headers;
  eval source labels.
- **Refund agent:** every refund guard, human-approval limits, idempotency, bad tool calls, the loop (tools → answer,
  step limit, gateway errors), conversation ownership, and a run against the real gateway with Anthropic tool calls.
- **CI** (`.github/workflows/ci.yml`) also brings up the full stack with real Postgres and Redis via Docker
  Compose and runs `scripts/smoke.sh`.
