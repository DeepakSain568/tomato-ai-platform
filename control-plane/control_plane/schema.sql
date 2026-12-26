-- Control-plane schema (idempotent; applied at startup). Later phases add prompts, evals, traces.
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