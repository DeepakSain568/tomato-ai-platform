"""Gateway settings, read from environment variables."""
import os
from dataclasses import dataclass, field


def _env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _env(name: str, default):
    raw = os.getenv(name)
    return type(default)(raw) if raw not in (None, "") else default


@dataclass
class Settings:
    # Enables /api/eval/* hooks and the X-Tomato-Chaos header. Never enable in real production.
    eval_mode: bool = field(default_factory=lambda: _env_bool("TOMATO_EVAL_MODE"))
    # Swagger UI at /v1/docs (+ /v1/openapi.json), reachable through the edge. Calls still need a team key.
    api_docs: bool = field(default_factory=lambda: _env_bool("TOMATO_API_DOCS", True))
    redis_url: str = field(default_factory=lambda: os.getenv("REDIS_URL", ""))

    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))
    openai_base_url: str = field(default_factory=lambda: os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    anthropic_api_key: str = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""))
    anthropic_base_url: str = field(default_factory=lambda: os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com"))
    # Comma-separated provider names served by the in-process mock (load tests / no-key demos).
    mock_providers: str = field(default_factory=lambda: os.getenv("TOMATO_MOCK_PROVIDERS", ""))

    # Timeouts (seconds)
    connect_timeout_s: float = field(default_factory=lambda: _env("TOMATO_CONNECT_TIMEOUT_S", 5.0))
    request_timeout_s: float = field(default_factory=lambda: _env("TOMATO_REQUEST_TIMEOUT_S", 60.0))
    first_chunk_timeout_s: float = field(default_factory=lambda: _env("TOMATO_FIRST_CHUNK_TIMEOUT_S", 20.0))

    # Retries: bounded, exponential backoff with full jitter
    max_retries_per_model: int = field(default_factory=lambda: _env("TOMATO_MAX_RETRIES", 1))
    backoff_base_s: float = field(default_factory=lambda: _env("TOMATO_BACKOFF_BASE_S", 0.1))
    backoff_cap_s: float = field(default_factory=lambda: _env("TOMATO_BACKOFF_CAP_S", 1.0))

    # Circuit breaker (per provider)
    cb_failure_threshold: int = field(default_factory=lambda: _env("TOMATO_CB_THRESHOLD", 5))
    cb_window_s: float = field(default_factory=lambda: _env("TOMATO_CB_WINDOW_S", 30.0))
    cb_cooldown_s: float = field(default_factory=lambda: _env("TOMATO_CB_COOLDOWN_S", 30.0))

    # Team defaults (used by /api/eval/team when a field is omitted)
    default_rpm: int = field(default_factory=lambda: _env("TOMATO_DEFAULT_RPM", 60))
    default_budget_inr: float = field(default_factory=lambda: _env("TOMATO_DEFAULT_BUDGET_INR", 1000.0))
    default_policy: str = field(default_factory=lambda: os.getenv("TOMATO_DEFAULT_POLICY", "cheapest"))

    # Optional JSON overrides
    models_json: str = field(default_factory=lambda: os.getenv("TOMATO_MODELS_JSON", ""))
    bootstrap_teams_json: str = field(default_factory=lambda: os.getenv("TOMATO_BOOTSTRAP_TEAMS", ""))

    config_poll_s: float = field(default_factory=lambda: _env("TOMATO_CONFIG_POLL_S", 2.0))
    trace_stream: str = field(default_factory=lambda: os.getenv("TOMATO_TRACE_STREAM", "tomato:traces"))

    # ---- Response cache (Phase 4). Enabled per team in the admin UI; these are infrastructure knobs.
    # Exact-match entries live in Redis. Semantic entries live in pgvector when a DSN is set,
    # otherwise in a bounded per-process index (dev/tests only: not shared across replicas).
    cache_database_url: str = field(default_factory=lambda: os.getenv("TOMATO_CACHE_DATABASE_URL", ""))
    cache_index: str = field(default_factory=lambda: os.getenv("TOMATO_CACHE_INDEX", ""))   # pgvector|memory|off
    cache_embedder: str = field(default_factory=lambda: os.getenv("TOMATO_CACHE_EMBEDDER", "hashing"))  # hashing|openai
    cache_embed_dim: int = field(default_factory=lambda: _env("TOMATO_CACHE_EMBED_DIM", 384))
    cache_embed_model: str = field(default_factory=lambda: os.getenv("TOMATO_CACHE_EMBED_MODEL", "text-embedding-3-small"))
    cache_lookup_timeout_ms: float = field(default_factory=lambda: _env("TOMATO_CACHE_LOOKUP_TIMEOUT_MS", 150.0))
    cache_max_response_chars: int = field(default_factory=lambda: _env("TOMATO_CACHE_MAX_RESPONSE_CHARS", 100_000))

    # ---- Load tests / demos: latency of the in-process mock provider (TOMATO_MOCK_PROVIDERS)
    mock_latency_ms: float = field(default_factory=lambda: _env("TOMATO_MOCK_LATENCY_MS", 200.0))

    # ---- Shadow traffic (Phase 6). Enabled per team in the admin UI; this caps background calls per gateway.
    shadow_max_inflight: int = field(default_factory=lambda: _env("TOMATO_SHADOW_MAX_INFLIGHT", 16))