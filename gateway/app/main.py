
"""Gateway entrypoint: `uvicorn app.main:app`. Tests call create_app() with fakes injected."""
import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
from fastapi import FastAPI

from .api import chat, meta
from .cache import build_cache
from .catalog import load_catalog
from .config_sync import ConfigSync
from .config import Settings
from .pipeline.budget import Budget
from .prompts import PromptRegistry
from .providers.registry import build_providers
from .routing.circuit_breaker import CircuitBreaker
from .routing.executor import Executor
from .routing.latency_stats import LatencyStats
from .routing.router import Router
from .shadow import ShadowRunner
from .store import MemoryStore, RedisStore
from .teams import Team, TeamRegistry
from .telemetry import log_redaction
from .telemetry.tracer import Tracer

logging.basicConfig(level=logging.INFO)


def create_app(settings: Settings | None = None, store=None, transport: httpx.AsyncBaseTransport | None = None,
               providers: dict | None = None, clock=time.time, sleep=asyncio.sleep) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log_redaction.install()
        st_store = store or (RedisStore(settings.redis_url) if settings.redis_url else MemoryStore(clock))
        client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(settings.request_timeout_s, connect=settings.connect_timeout_s),
            limits=httpx.Limits(max_connections=1000, max_keepalive_connections=200),
        )
        provs = providers if providers is not None else build_providers(settings, client)
        if not provs:
            raise RuntimeError("No providers configured: set OPENAI_API_KEY / ANTHROPIC_API_KEY "
                               "or TOMATO_MOCK_PROVIDERS")
        catalog = load_catalog(settings.models_json, set(provs))
        breaker = CircuitBreaker(st_store, settings.cb_failure_threshold, settings.cb_window_s,
                                 settings.cb_cooldown_s, clock)
        latency = LatencyStats(st_store)
        teams = TeamRegistry(st_store)
        for t in json.loads(settings.bootstrap_teams_json or "[]"):
            key = t.pop("api_key")
            await teams.create(Team(**t), api_key=key)
        app.state.tomato = SimpleNamespace(
            settings=settings, store=st_store, clock=clock, providers=provs, catalog=catalog,
            breaker=breaker, teams=teams, budget=Budget(st_store), tracer=Tracer(st_store, settings.trace_stream),
            router=Router(catalog, latency), executor=Executor(provs, breaker, latency, settings, sleep),
            prompts=PromptRegistry(st_store),
        )
        app.state.tomato.shadow = ShadowRunner(app.state.tomato, settings.shadow_max_inflight)
        app.state.tomato.cache = cache = await build_cache(settings, st_store, client, clock)
        cache.start()
        app.state.tomato.sync = sync = ConfigSync(app.state.tomato, settings.config_poll_s)
        await sync.check()                                   # catalog from control plane if present
        await st_store.set("tomato:providers", json.dumps(sorted(provs)))   # read by control plane
        sync.start()
        yield
        await sync.stop()
        await app.state.tomato.shadow.drain()
        await cache.close()
        await app.state.tomato.tracer.drain()
        await client.aclose()

    # Swagger UI under /v1 so it is reachable through the edge (nginx proxies /v1/* here).
    docs = settings.api_docs
    app = FastAPI(title="Tomato AI Gateway", lifespan=lifespan,
                  description="OpenAI-compatible chat completions. Click **Authorize** and paste a **team API key**.",
                  docs_url="/v1/docs" if docs else None, redoc_url=None,
                  openapi_url="/v1/openapi.json" if docs else None)
    app.include_router(chat.router)
    app.include_router(meta.router)
    if docs:
        _add_team_key_scheme(app)
    return app


def _add_team_key_scheme(app: FastAPI) -> None:
    """The chat handler reads the Authorization header itself; declare it for Swagger's Authorize button."""
    from fastapi.openapi.utils import get_openapi

    def openapi():
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
            schema.setdefault("components", {}).setdefault("securitySchemes", {})["TeamKey"] = {
                "type": "http", "scheme": "bearer", "description": "Team API key (shown once when a key is created)"}
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi


app = create_app()