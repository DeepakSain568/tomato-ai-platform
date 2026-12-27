import os
from dataclasses import dataclass, field


def _b(name: str) -> bool:
    return os.getenv(name, "false").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", ""))
    redis_url: str = field(default_factory=lambda: os.getenv("REDIS_URL", ""))
    admin_token: str = field(default_factory=lambda: os.getenv("TOMATO_ADMIN_TOKEN", ""))
    eval_mode: bool = field(default_factory=lambda: _b("TOMATO_EVAL_MODE"))
    default_rpm: int = field(default_factory=lambda: int(os.getenv("TOMATO_DEFAULT_RPM", "60")))
    default_budget_inr: float = field(default_factory=lambda: float(os.getenv("TOMATO_DEFAULT_BUDGET_INR", "1000")))
    default_policy: str = field(default_factory=lambda: os.getenv("TOMATO_DEFAULT_POLICY", "cheapest"))
    # Used for /api/eval/providers only if the gateway has not published its provider list yet
    fallback_providers: str = field(default_factory=lambda: os.getenv("TOMATO_PROVIDERS", "openai,anthropic"))
    trace_stream: str = field(default_factory=lambda: os.getenv("TOMATO_TRACE_STREAM", "tomato:traces"))
    trace_group: str = field(default_factory=lambda: os.getenv("TOMATO_TRACE_GROUP", "trace-writers"))
    cors_origins: str = field(default_factory=lambda: os.getenv("TOMATO_CORS_ORIGINS", "http://localhost:5173"))
    # Phase 5: the eval runner calls the gateway like any client (inside compose: http://gateway:8080)
    gateway_url: str = field(default_factory=lambda: os.getenv("TOMATO_GATEWAY_URL", "http://gateway:8080"))
    # Refund agent (Phase 6) is reached only through /api/agent/* (admin token). Empty = feature off.
    refund_agent_url: str = field(default_factory=lambda: os.getenv("TOMATO_REFUND_AGENT_URL", "http://refund-agent:8090"))
    refund_agent_timeout_s: float = field(default_factory=lambda: float(os.getenv("TOMATO_REFUND_AGENT_TIMEOUT_S", "90")))
    # Swagger UI at /api/docs (+ /api/openapi.json). Schema only, calls still need the admin token.
    api_docs: bool = field(default_factory=lambda: os.getenv("TOMATO_API_DOCS", "true").strip().lower() in ("1", "true", "yes", "on"))
    eval_timeout_s: float = field(default_factory=lambda: float(os.getenv("TOMATO_EVAL_TIMEOUT_S", "120")))
