# Tomato AI Platform

An internal **LLM gateway platform**. Every team calls one **OpenAI-compatible endpoint**
(`POST /v1/chat/completions`) instead of calling OpenAI or Anthropic directly. In between, the platform handles:

- **Access & limits:** per-team API keys, requests-per-minute limits, monthly ₹ and token budgets
- **Safety:** PII redaction (Indian phone, email, Aadhaar, PAN; Indic digits), blocked topics, JSON-schema output validation with one repair
- **Reliability:** routing (`cheapest` / `fastest` / `best_quality`), retries with backoff and jitter, fallback across providers, circuit breakers, SSE streaming
- **Cost:** exact and semantic response cache
- **Quality:** prompt registry with versions and labels, eval runs that gate production releases, shadow traffic to test candidate models
- **Visibility:** a trace for every request, a dashboard, an audit log and an admin UI

> 📐 **How it works inside:** [ARCHITECTURE.md](ARCHITECTURE.md) (request flow, diagrams, data stores, failure modes, guardrail details, test coverage).
> 🤖 **Using an AI assistant on this repo?** Share [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) instead of the whole codebase.

---

## Services

`docker compose up` starts **6 containers**, plus 1 optional (7 in total). **Port 8080 (edge) is the only entry point**: admin UI, refund agent UI, both APIs and their Swagger docs are all served from it.

| # | Service | Tech | Port | What it does |
|---|---|---|---|---|
| 1 | **edge** | nginx | **8080** (only public port) | Serves the admin UI; proxies `/v1/*` → gateway and `/api/*` → control-plane |
| 2 | **gateway** | FastAPI | internal 8080 | Handles every LLM request (auth → limits → PII → topics → cache → routing → budget → provider → trace) |
| 3 | **control-plane** | FastAPI | 8001 (dev only) | Admin API: teams, keys, models, prompts, evals, traces, stats, audit. Runs evals |
| 4 | **trace-worker** | Python | – | Moves request traces from Redis into Postgres (can run several copies) |
| 5 | **postgres** | Postgres 16 + pgvector | – | Source of truth: config, audit, traces, prompts, evals, semantic cache vectors |
| 6 | **redis** | Redis 7 | – | Gateway runtime: config projection, rate/budget counters, circuit breakers, exact cache, trace stream |
| 7 | **refund-agent** *(optional)* | FastAPI | internal 8090 (not published) | Reference app: a refund support agent that uses the gateway (`--profile agent`). Used from the admin UI's **Refund agent** page through `/api/agent/*` |

## How they connect

```
 Team apps / OpenAI SDK ─┐
                         ├──►  edge :8080 ──/v1──►  gateway ──► OpenAI / Anthropic
 Browser (admin UI) ─────┘          │                  │  ▲  ▲
                                    │                  │  │  └── model calls ── refund-agent (internal)
                                    │                  │  │ reads config,              ▲
                                    │                  │  │ counters, cache            │ /api/agent/* (admin token)
                                    └──/api──► control-plane ─────────────────────────┘
                                                 │  │  └──writes config──► Redis
                                                 │  │                       │ tomato:traces stream
                                                 │  └─ eval calls ─► gateway│
                                                 ▼                          ▼
                                             Postgres ◄──── inserts ── trace-worker
                                       (+ pgvector, read by gateway for semantic cache)
```

| From → To | Why |
|---|---|
| Clients → edge → **gateway** | All LLM traffic (`/v1/chat/completions`, `/v1/models`) |
| Admin UI → edge → **control-plane** | All admin actions (`/api/*`, Bearer admin token) |
| control-plane → **Postgres** | Stores all configuration and history |
| control-plane → **Redis** | Writes a config copy for the gateway (`team:*`, `apikey:*`, `prompt:*`, `catalog:models`) and bumps `config:version` |
| gateway → **Redis** | Reads config (checks `config:version` every 2 s); rate limits, budgets, circuit breakers, exact cache; appends traces |
| gateway → **Postgres (pgvector)** | Semantic cache lookups only. Gateway never reads config from Postgres |
| gateway → **OpenAI / Anthropic** | Model calls (or the built-in mock provider) |
| trace-worker → Redis → **Postgres** | Reads the `tomato:traces` stream and writes the `traces` table |
| control-plane → **gateway** | Eval runs call the real gateway with a temporary team key |
| refund-agent → **gateway** | Every model call, using the `refund-agent` prompt at the `production` label |
| control-plane → **refund-agent** | Admin UI **Refund agent** page: `/api/agent/{healthz,customers,chat,refunds,tickets}` forwarded with the admin token checked first |

Diagrams and the reasoning behind each connection are in [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Setup

**Prerequisites:** Docker + Docker Compose. For local development without Docker: Python 3.12 and Node 22 (the versions used by the Dockerfiles and CI).

```bash
# 1. Configure
cp .env.example .env
#    set TOMATO_ADMIN_TOKEN to a long random string
#    set OPENAI_API_KEY / ANTHROPIC_API_KEY
#    or, with no keys and no cost: TOMATO_MOCK_PROVIDERS=openai,anthropic

# 2. Start
docker compose up -d --build

# 3. Open the admin UI and log in with TOMATO_ADMIN_TOKEN
open http://localhost:8080

# 4. (optional) End-to-end check of the running stack
./scripts/smoke.sh http://localhost:8080 <admin-token>
```

> ⚠️ Seeded model prices and IDs are placeholders. **Set real prices on the Models page** before relying on ₹ budgets.
> ⚠️ `TOMATO_EVAL_MODE=true` enables test hooks (`/api/eval/*`, `X-Tomato-Chaos`). **Set it to `false` in any real deployment.**

All settings, with defaults, are listed in [`.env.example`](.env.example).

---

## Usage

### 1. Create a team and get an API key
Admin UI → **Overview → Create team**. Set the policy, RPM limit and ₹ budget. The API key is shown **once**; copy it.

### 2. Call the gateway
Any OpenAI SDK works. Point it at the gateway:

```python
from openai import OpenAI
client = OpenAI(base_url="http://localhost:8080/v1", api_key="<team key>")
r = client.chat.completions.create(
    model="auto",                       # or a specific model; "auto" = team routing policy
    messages=[{"role": "user", "content": "Summarise my last order"}],
    stream=True,                        # SSE streaming supported
)
```

```bash
curl -i localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer <team key>" -H 'content-type: application/json' \
  -d '{"model":"auto","messages":[{"role":"user","content":"hi"}]}'
```

Response headers show what happened: `X-Tomato-Provider`, `X-Tomato-Model`, `X-Tomato-Fallback`, `X-Tomato-Cost-Inr`,
`X-Tomato-Cache`, `X-Tomato-PII-Redacted`, `X-Tomato-Trace-Id`. See [ARCHITECTURE.md §15.5](ARCHITECTURE.md#155-response-headers) for the full list.

Useful request options:
- `response_format: {"type":"json_schema", ...}`: validated JSON output (one automatic repair attempt)
- `X-Tomato-Route: <name>`: use a per-route routing policy set for the team
- `X-Tomato-Cache: bypass | refresh`: skip the cache, or skip reading it but still store the answer

### 3. Manage from the admin UI

| Page | Use it to |
|---|---|
| **Overview** | See all teams, spend vs budget, provider health; create teams |
| **Team** | Edit limits, budgets, policy, blocked topics, allowed models, cache, shadow traffic; create or revoke keys |
| **Models** | Edit the model catalog: prices per 1M tokens, quality score, enabled |
| **Dashboard** | Requests, errors, latency p50/p95/p99, ₹ spend, cache hit rate |
| **Traces** | Inspect any request: routing, retries, PII counts, schema result, cost |
| **Prompts** | Version prompts with `{{variables}}`, preview rendering, move `staging`/`production` labels |
| **Evals** | Build datasets, run a prompt version against them, compare runs |
| **Shadow** | Compare a candidate model with production on real (redacted) traffic |
| **Audit** | Every admin change with who made it and a before/after diff |
| **Refund agent** | Chat as a demo customer, see the tools the agent used, refunds issued, human tickets, and links to the traces |
| **API docs** | Links to Swagger UI for the control plane (`/api/docs`) and gateway (`/v1/docs`), with reachability status |

### API docs (Swagger)
| API | Swagger UI | OpenAPI spec | Authorize with |
|---|---|---|---|
| Control plane (incl. refund agent, tag `refund-agent`) | `http://<host>:8080/api/docs` | `/api/openapi.json` | admin token |
| Gateway | `http://<host>:8080/v1/docs` | `/v1/openapi.json` | a team API key |

Also linked from the admin UI's **API docs** page. The docs show the schema only, and every call still needs a token.
Set `TOMATO_API_DOCS=false` to hide them. Swagger UI loads its assets from a CDN, so the browser needs internet access.

### 4. Release a prompt safely
1. **Prompts:** create a new version and point the `staging` label at it.
2. **Evals:** run it against the team's dataset.
3. If the run completes and passes, move the `production` label. Apps pick it up within about 2 s with no redeploy.
   Moving it without a passing eval needs an explicit override.

### 5. Try the refund agent (optional)
```bash
python scripts/seed_refund_demo.py --token <admin-token>    # creates team "refunds", prompt, dataset, eval; prints a key
#   add --force when using mock providers (mock models can't pass the judged eval cases)
# put the printed key in .env as TOMATO_REFUND_API_KEY, then:
docker compose --profile agent up -d --build refund-agent
```
Open the admin UI → **Refund agent**, pick a customer and chat. The agent has no public port; everything goes
through the control plane with your admin token. From a script:
```bash
curl -s localhost:8080/api/agent/chat -H "Authorization: Bearer <admin-token>" -H 'content-type: application/json' \
  -d '{"customer_id":"cus_asha","message":"My kettle from ORD1001 arrived broken"}'
curl -s -H "Authorization: Bearer <admin-token>" localhost:8080/api/agent/refunds
```
Refund rules (ownership, 30-day window, ₹2,000 approval threshold, ₹5,000 daily cap, idempotency) are enforced in code, not by the model.
With mock providers the agent never calls tools; you need real keys to see the full behaviour.

---

## Development

```bash
# Tests
cd gateway            && pip install -r requirements-dev.txt && pytest -q   # 112 tests
cd control-plane      && pip install -r requirements-dev.txt && pytest -q   # 44 tests (needs ../apps/refund-agent on the path; set in pytest.ini)
cd apps/refund-agent  && pip install -r requirements-dev.txt && pytest -q   # 16 tests
cd admin-ui && npm install && npm run typecheck && npm run smoke            # 26 UI checks

# Admin UI with hot reload (proxies /api to control-plane on :8001, /v1 and /healthz to the edge on :8080)
cd admin-ui && npm run dev

# Load test (gateway + mock providers, one command)
loadtest/run_local.sh 100 20 200
python loadtest/loadtest.py --base http://localhost:8080 --key <team key> --rps 100 --duration 60 [--stream]
```

CI (`.github/workflows/ci.yml`) runs all test suites and the load-test overhead check, and starts the full stack with Docker Compose to run `scripts/smoke.sh`.

## Repository layout

```
gateway/              LLM gateway (data plane)
control-plane/        Admin API, config projection, eval runner, trace worker
admin-ui/             React + Vite admin console (served by nginx "edge")
apps/refund-agent/    Reference app built on the gateway
loadtest/             Open-loop load generator
scripts/              smoke.sh (end-to-end checks), seed_refund_demo.py
docker-compose.yml    All services
ARCHITECTURE.md       How it works: flows, diagrams, design decisions, details
PROJECT_CONTEXT.md    Short summary to share with AI assistants
```

## Status
All six phases are implemented: core gateway, guardrails, resilience, control plane and UI, cache, traces, prompts, evals, shadow traffic, refund agent and load test.
All unit and integration test suites pass. **Not yet checked on a live stack:** Docker Compose with real Postgres and Redis, a production UI build with real React dependencies, and real provider calls.
See [PROJECT_CONTEXT.md §10](PROJECT_CONTEXT.md#10-not-yet-verified--next-steps).