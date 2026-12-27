# Tomato AI Platform — Project Context (for AI assistants)

> Paste this file at the start of a new chat instead of sharing the whole repo.
> Then share ONLY the files you want changed (plus any file they import that you're asking about).
> Last updated: 23 Dec 2026 — state after Phase 6.1 (single entry point: refund agent UI + Swagger links in admin UI).

## 1. What it is

An internal **LLM gateway platform**. Every team's app calls one OpenAI-compatible endpoint
(`POST /v1/chat/completions`, optional SSE streaming). The gateway handles auth, rate limits, PII
redaction, topic guardrails, caching, routing/fallback across OpenAI/Anthropic, budgets (₹), schema
validation, prompt registry rendering, tracing and shadow traffic. A **control plane** (admin API +
Postgres) owns config and projects it into Redis for the gateway. An **admin UI** (React/Vite)
manages it. A **refund-agent** reference app shows a team consuming the gateway.

## 2. Stack

- Python 3 / FastAPI: `gateway/`, `control-plane/`, `apps/refund-agent/`
- Postgres 16 + pgvector (`pgvector/pgvector:pg16`), Redis 7
- React + TypeScript + Vite admin UI (`admin-ui/`), hash routing, served by nginx `edge`
- Docker Compose; GitHub Actions CI (`.github/workflows/ci.yml`)
- Tests: pytest (in-memory store/repo fakes), `admin-ui/scripts/smoke.cjs`, `scripts/smoke.sh` (live stack)

## 3. Services (docker-compose.yml)

| Service       | Port                         | Role                                                                                          |
| ------------- | ---------------------------- | --------------------------------------------------------------------------------------------- |
| postgres      | –                            | source of truth (teams, keys, models, audit, traces, prompts, evals, cache vectors)           |
| redis         | –                            | gateway runtime state + config projection + trace stream                                      |
| control-plane | 8001 (dev only)              | admin API `/api/*`, projection to Redis, eval runner                                          |
| gateway       | 8080 via edge                | `/v1/chat/completions`, `/v1/models`, `/healthz`                                              |
| trace-worker  | –                            | Redis stream `tomato:traces` → Postgres `traces` (scalable)                                   |
| edge (nginx)  | **8080**                     | **single entry point**: admin UI + reverse proxy for `/v1` and `/api` (incl. Swagger)         |
| refund-agent  | internal 8090, not published | profile `agent`; needs `TOMATO_REFUND_API_KEY`; reached only via control plane `/api/agent/*` |

## 4. Gateway request pipeline (`gateway/app/api/chat.py`)

1. Auth (API key hash → `apikey:{hash}` in Redis → team)
2. Validate request; if a prompt is referenced, render registry version in front of `messages`
3. Per-key rate limit (`rl:{key_hash}:{window}`)
4. **PII redaction** — everything after this sees only redacted text
5. Blocked topics (no provider call)
6. Response cache (exact + semantic; fail-open on timeout)
7. Routing (policy e.g. `cheapest`; latency stats; circuit breaker)
8. Budgets: token cap + reserve estimated ₹ (`spend:{team}:{month}`, `tokens:{team}:{month}`)
9. Provider call with bounded retries, exponential backoff + jitter, fallback
   10a. Non-stream: schema validation/repair 10b. Stream: SSE once first chunk arrives
   Then: trace emitted to `tomato:traces`; optional background **shadow** call (redacted, capped by `TOMATO_SHADOW_MAX_INFLIGHT`).

Response headers: `X-Tomato-Trace-Id, -Provider, -Model, -Route, -Fallback, -Cost-Inr, -Cache, -Cache-Type,
-Cache-Similarity, -PII-Redacted, -Schema, -Prompt, -Source`. Request/test headers: `X-Tomato-Chaos`
(only with `TOMATO_EVAL_MODE`), `X-Tomato-Eval-Run`, `X-Tomato-Source`.

## 5. Control-plane API (all `/api/*` require admin token, except eval hooks)

- **admin.py**: `GET /me`, `GET /overview`, `GET|POST /teams`, `GET|PATCH /teams/{id}`,
  `POST /teams/{id}/keys`, `POST /keys/{key_id}/revoke`, `GET /models`, `PUT|DELETE /models/{name}`,
  `GET /providers`, `GET /audit`, `POST /admin/resync`
- **observability.py**: `GET /traces`, `GET /traces/{id}`, `GET /stats`, `GET /shadow`, `GET /pipeline`,
  `POST /teams/{id}/cache/purge`
- **prompts.py** (`/api/prompts`): list/create, `GET|PATCH /{id}`, `POST /{id}/versions`,
  `PUT|DELETE /{id}/labels/{label}`, `POST /{id}/render`
- **evals.py** (`/api/evals`): `datasets` CRUD, `GET|POST /runs`, `GET /runs/{id}`, `POST /runs/{id}/cancel`, `GET /compare`
- **agent.py** (`/api/agent`, admin token): `GET /healthz`, `GET /customers`, `POST /chat`, `GET /refunds`, `GET /tickets`, forwarded to the refund agent (`TOMATO_REFUND_AGENT_URL`). 503 if not reachable, agent 4xx passed through, 5xx → 502
- **Swagger:** control plane `/api/docs` + `/api/openapi.json` (AdminToken bearer scheme); gateway `/v1/docs` + `/v1/openapi.json` (TeamKey bearer scheme). `TOMATO_API_DOCS=false` hides both
- **eval_hooks.py** (`/api/eval`, only when `TOMATO_EVAL_MODE=true`): `POST /team`, `GET /providers` — test hooks

## 6. Data

**Postgres tables** (`control-plane/control_plane/schema.sql`): `teams`, `api_keys`, `models`, `audit_log`,
`traces` (source, shadow_of indexes), `prompts`, `prompt_versions`, `prompt_labels`, `eval_datasets`,
`eval_runs`, `eval_results` (+ pgvector cache index).

**Redis keys**: `team:{id}`, `apikey:{hash}`, `prompt:{team_id}:{name}…` (projections written by
`projection.py`), `config:version` (gateway polls, `TOMATO_CONFIG_POLL_S`), `tomato:providers`,
`rl:*`, `spend:*`, `tokens:*`, `cache:x:{team}:{sha}` (exact cache), stream `tomato:traces`,
`tomato:trace_worker:heartbeat`.

## 7. Admin UI pages (`admin-ui/src/pages`)

Login, Overview, TeamDetail (keys, budgets, cache, shadow settings), Models, Audit, Dashboard, Traces
(source/prompt/shadow filters), Prompts (versions, labels, render preview), Evals (datasets, runs,
`#/evals/compare`), Shadow, **Refund agent** (`#/agent`: chat as demo customer, tool actions, ledger, trace links),
**API docs** (`#/docs`: Swagger links + reachability). API client: `src/api.ts`; types: `src/types.ts`.

## 8. Key design decisions (don't undo without reason)

- Prompt versions are **immutable**; labels point to versions. Promoting to `production` requires a completed eval unless `force`.
- Prompt rendering = literal substitution; PII redaction runs **after** rendering.
- Eval runs go through the real gateway, bypass cache, carry eval source marker, are billed to the team,
  use a temporary API key that is revoked on completion/failure/cancel/shutdown. Shutdown → `failed` ("interrupted: control plane shutting down"); user cancel → `cancelled`.
- Shadow traces excluded from dashboard totals; shadow skipped on ineligible/budget/capacity.
- Refund agent: business rules in code, not the model — customer-scoped lookup, delivered only, 30-day
  window, amount ≤ remaining refundable, idempotent per conversation/order, >₹2,000 → human ticket,
  ₹5,000/day auto cap, max 6 model calls then escalate. Demo takes `customer_id` in body (prod must use auth identity). In-memory store.
- Chaos injection (`routing/chaos.py`) only active in eval mode — test-only.

## 9. Phase status

| Phase | Scope                                                                                                       | Status |
| ----- | ----------------------------------------------------------------------------------------------------------- | ------ |
| 1–3   | Gateway core, guardrails (PII/topics/schema), routing/resilience, control plane, admin UI base              | Done   |
| 4     | Response cache, trace ingestion, Dashboard/Traces                                                           | Done   |
| 5     | Prompt registry, evals, promotion gate                                                                      | Done   |
| 6     | Shadow traffic, refund agent, load test                                                                     | Done   |
| 6.1   | Single entry point: refund agent UI in admin UI via `/api/agent/*`, Swagger links (`/api/docs`, `/v1/docs`) | Done   |

Last test results: gateway **112 passed**, control plane **44 passed**, refund agent **16 passed**, UI smoke **26 passed** (simplified React type shim).
Load test (mock providers, 1 vCPU, in-memory store): 30–150 rps non-stream no errors; 50 rps stream no errors; 200 rps invalid (client saturated).

## 10. Not yet verified / next steps

1. `docker compose up` + `./scripts/smoke.sh http://localhost:8080 <admin-token>` against real Postgres/Redis.
2. `cd admin-ui && npm install && npm run typecheck && npm run smoke && npm run build` with real React deps.
3. Refund demo with real provider keys (`scripts/seed_refund_demo.py`; use `--force` with mocks).
4. Re-run load test on a multi-core runner before trusting capacity numbers / CI thresholds.

## 11. Run locally

```bash
cp .env.example .env        # set TOMATO_ADMIN_TOKEN; keys or TOMATO_MOCK_PROVIDERS=openai,anthropic
docker compose up -d --build            # UI + API at http://localhost:8080
docker compose --profile agent up -d    # refund agent (UI: admin UI → Refund agent)
cd gateway && pytest ; cd ../control-plane && pytest ; cd ../apps/refund-agent && pytest
./loadtest/run_local.sh
```

## 12. File map

```
gateway/app/        api/{chat,meta,errors}.py  pipeline/{budget,limits}.py  pipeline/guardrails/{pii,schema,topics,topic_lexicon}.py
                    routing/{router,executor,circuit_breaker,latency_stats,chaos}.py  providers/{base,registry,openai_adapter,anthropic_adapter,mock_adapter}.py
                    cache/{embedder,index,response_cache}.py  telemetry/{tracer,log_redaction}.py
                    prompts.py shadow.py store.py teams.py catalog.py config.py config_sync.py main.py
control-plane/control_plane/  api/{admin,deps,observability,prompts,evals,eval_hooks,agent}.py  repo/{base,memory,postgres}.py
                    service.py projection.py kv.py prompts.py evals.py traces.py trace_worker.py models.py config.py schema.sql main.py
apps/refund-agent/  agent/{main,loop,tools,store}.py  data/orders.json  registry/*.json  tests/test_agent.py
admin-ui/src/       App.tsx api.ts types.ts format.ts useAsync.ts components/{ui,charts}.tsx pages/*.tsx
loadtest/           loadtest.py run_local.sh
scripts/            smoke.sh seed_refund_demo.py
```

## 13. How to ask for help next time

"Here is PROJECT_CONTEXT.md. I want to <change>. Attached: <only the files involved>."
If an error: paste the full traceback + the command you ran.
