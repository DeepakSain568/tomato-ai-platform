-- Control-plane schema (idempotent; applied at startup).
CREATE TABLE IF NOT EXISTS teams (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,
    policy          TEXT NOT NULL DEFAULT 'cheapest'
                    CHECK (policy IN ('cheapest', 'fastest', 'best_quality')),
    rpm             INTEGER NOT NULL CHECK (rpm > 0),
    budget_inr      NUMERIC(14, 4) NOT NULL CHECK (budget_inr >= 0),
    token_budget    BIGINT CHECK (token_budget IS NULL OR token_budget >= 0),
    blocked_topics  JSONB NOT NULL DEFAULT '[]',
    allowed_models  JSONB,                       -- NULL = every enabled model
    route_policies  JSONB NOT NULL DEFAULT '{}', -- {"route-name": "fastest"}
    disabled        BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS api_keys (
    id          TEXT PRIMARY KEY,
    team_id     TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    key_hash    TEXT NOT NULL UNIQUE,           -- sha256; plaintext is shown once and never stored
    prefix      TEXT NOT NULL,                  -- first chars, to recognise a key in the UI
    label       TEXT,
    rpm         INTEGER CHECK (rpm IS NULL OR rpm > 0),   -- per-key override of team RPM
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS api_keys_team_idx ON api_keys(team_id);

CREATE TABLE IF NOT EXISTS models (
    name                TEXT PRIMARY KEY,
    provider            TEXT NOT NULL,
    inr_per_1m_input    NUMERIC(14, 4) NOT NULL CHECK (inr_per_1m_input >= 0),
    inr_per_1m_output   NUMERIC(14, 4) NOT NULL CHECK (inr_per_1m_output >= 0),
    quality             INTEGER NOT NULL CHECK (quality BETWEEN 0 AND 100),
    default_latency_ms  INTEGER NOT NULL CHECK (default_latency_ms > 0),
    enabled             BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_log (
    id         BIGSERIAL PRIMARY KEY,
    at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    entity     TEXT NOT NULL,
    entity_id  TEXT NOT NULL,
    detail     JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS audit_log_at_idx ON audit_log(at DESC);

-- Phase 4: per-team response cache settings
ALTER TABLE teams ADD COLUMN IF NOT EXISTS cache_enabled   BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE teams ADD COLUMN IF NOT EXISTS cache_ttl_s     INTEGER NOT NULL DEFAULT 3600
    CHECK (cache_ttl_s BETWEEN 60 AND 2592000);
ALTER TABLE teams ADD COLUMN IF NOT EXISTS cache_threshold DOUBLE PRECISION NOT NULL DEFAULT 0.92
    CHECK (cache_threshold BETWEEN 0.5 AND 1.0);
ALTER TABLE teams ADD COLUMN IF NOT EXISTS cache_epoch     INTEGER NOT NULL DEFAULT 0;

-- Phase 4: request traces, written by the trace worker from the Redis stream (at-least-once,
-- deduplicated by trace_id). Text previews are PII-redacted by the gateway before publishing.
CREATE TABLE IF NOT EXISTS traces (
    trace_id          TEXT PRIMARY KEY,
    ts                TIMESTAMPTZ NOT NULL,
    team_id           TEXT,
    status            TEXT NOT NULL,
    http_status       INTEGER,
    requested_model   TEXT,
    provider          TEXT,
    model             TEXT,
    policy            TEXT,
    route             TEXT,
    stream            BOOLEAN NOT NULL DEFAULT FALSE,
    fallback          BOOLEAN NOT NULL DEFAULT FALSE,
    cache_hit         BOOLEAN NOT NULL DEFAULT FALSE,
    cache_type        TEXT,
    latency_ms        DOUBLE PRECISION,
    provider_ms       DOUBLE PRECISION,
    overhead_ms       DOUBLE PRECISION,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_inr          DOUBLE PRECISION NOT NULL DEFAULT 0,
    cost_saved_inr    DOUBLE PRECISION NOT NULL DEFAULT 0,
    detail            JSONB NOT NULL DEFAULT '{}'      -- attempts, pii counts, previews, schema errors...
);
CREATE INDEX IF NOT EXISTS traces_ts_idx ON traces (ts DESC);
CREATE INDEX IF NOT EXISTS traces_team_ts_idx ON traces (team_id, ts DESC);
CREATE INDEX IF NOT EXISTS traces_status_ts_idx ON traces (status, ts DESC);

-- Phase 5: trace labels (api | eval | shadow), prompt used, shadow pairing
ALTER TABLE traces ADD COLUMN IF NOT EXISTS source         TEXT NOT NULL DEFAULT 'api';
ALTER TABLE traces ADD COLUMN IF NOT EXISTS shadow_of      TEXT;
ALTER TABLE traces ADD COLUMN IF NOT EXISTS prompt_name    TEXT;
ALTER TABLE traces ADD COLUMN IF NOT EXISTS prompt_version INTEGER;
CREATE INDEX IF NOT EXISTS traces_source_ts_idx ON traces (source, ts DESC);
CREATE INDEX IF NOT EXISTS traces_shadow_of_idx ON traces (shadow_of) WHERE shadow_of IS NOT NULL;

-- Phase 5: prompt registry. Versions are immutable; labels (production, staging, ...) point at a version.
CREATE TABLE IF NOT EXISTS prompts (
    id           TEXT PRIMARY KEY,
    team_id      TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    description  TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (team_id, name)
);

CREATE TABLE IF NOT EXISTS prompt_versions (
    prompt_id        TEXT NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    version          INTEGER NOT NULL CHECK (version > 0),
    messages         JSONB NOT NULL,             -- [{"role", "content"}] with {{variables}}
    model            TEXT,                       -- default model (caller may override)
    params           JSONB NOT NULL DEFAULT '{}',
    response_format  JSONB,
    variables        JSONB NOT NULL DEFAULT '[]',
    note             TEXT,
    created_by       TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (prompt_id, version)
);

CREATE TABLE IF NOT EXISTS prompt_labels (
    prompt_id   TEXT NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    label       TEXT NOT NULL,
    version     INTEGER NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (prompt_id, label),
    FOREIGN KEY (prompt_id, version) REFERENCES prompt_versions(prompt_id, version)
);

-- Phase 5: evals
CREATE TABLE IF NOT EXISTS eval_datasets (
    id           TEXT PRIMARY KEY,
    team_id      TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    description  TEXT,
    cases        JSONB NOT NULL,                 -- [{"id", "variables", "messages", "checks": [...]}]
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (team_id, name)
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id              TEXT PRIMARY KEY,
    team_id         TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    prompt_id       TEXT NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    prompt_name     TEXT NOT NULL,
    prompt_version  INTEGER NOT NULL,
    dataset_id      TEXT NOT NULL REFERENCES eval_datasets(id) ON DELETE CASCADE,
    dataset_name    TEXT NOT NULL,
    model           TEXT,                        -- override; NULL = prompt default / routing
    concurrency     INTEGER NOT NULL DEFAULT 4,
    status          TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    summary         JSONB NOT NULL DEFAULT '{}',
    error           TEXT,
    created_by      TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS eval_runs_team_idx ON eval_runs (team_id, created_at DESC);
CREATE INDEX IF NOT EXISTS eval_runs_prompt_idx ON eval_runs (prompt_id, prompt_version, created_at DESC);

CREATE TABLE IF NOT EXISTS eval_results (
    run_id      TEXT NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
    case_id     TEXT NOT NULL,
    idx         INTEGER NOT NULL,
    passed      BOOLEAN NOT NULL,
    score       DOUBLE PRECISION NOT NULL,
    http_status INTEGER,
    output      TEXT,                            -- model output (the model only saw PII-redacted input)
    checks      JSONB NOT NULL DEFAULT '[]',
    latency_ms  DOUBLE PRECISION,
    cost_inr    DOUBLE PRECISION NOT NULL DEFAULT 0,
    tokens      INTEGER NOT NULL DEFAULT 0,
    trace_id    TEXT,
    error       TEXT,
    PRIMARY KEY (run_id, case_id)
);

-- Phase 6: shadow traffic settings per team
ALTER TABLE teams ADD COLUMN IF NOT EXISTS shadow_enabled    BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE teams ADD COLUMN IF NOT EXISTS shadow_model      TEXT;
ALTER TABLE teams ADD COLUMN IF NOT EXISTS shadow_sample_pct DOUBLE PRECISION NOT NULL DEFAULT 0
    CHECK (shadow_sample_pct BETWEEN 0 AND 100);