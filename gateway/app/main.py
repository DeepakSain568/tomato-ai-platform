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
from .catalog import load_catalog
from .config_sync import ConfigSync
from .config import Settings
from .pipeline.budget import Budget
from .providers.registry import build_providers
from .routing.circuit_breaker import CircuitBreaker
from .routing.executor import Executor
from .routing.latency_stats import LatencyStats
from .routing.router import Router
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
        )
        app.state.tomato.sync = sync = ConfigSync(app.state.tomato, settings.config_poll_s)
        await sync.check()                                   # catalog from control plane if present
        await st_store.set("tomato:providers", json.dumps(sorted(provs)))   # read by control plane
        sync.start()
        yield
        await sync.stop()
        await app.state.tomato.tracer.drain()
        await client.aclose()

    app = FastAPI(title="Tomato AI Gateway", lifespan=lifespan)
    app.include_router(chat.router)
    app.include_router(meta.router)
    return app


app = create_app()