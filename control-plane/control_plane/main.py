"""Control plane: `uvicorn control_plane.main:app`. Owns Postgres; projects config to Redis."""
import logging

import httpx
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import admin, agent, eval_hooks, evals, observability, prompts
from .config import Settings
from .projection import Projector
from .service import ControlPlane

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("tomato.control_plane")


def create_app(settings: Settings | None = None, repo=None, kv=None, gateway=None,
               agent_client: httpx.AsyncClient | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not settings.admin_token:
            raise RuntimeError("Set TOMATO_ADMIN_TOKEN")
        _repo = repo
        if _repo is None:
            if not settings.database_url:
                raise RuntimeError("Set DATABASE_URL")
            from .repo.postgres import PostgresRepo
            _repo = PostgresRepo(settings.database_url)
        _kv = kv
        if _kv is None:
            if not settings.redis_url:
                raise RuntimeError("Set REDIS_URL")
            from .kv import RedisKV
            _kv = RedisKV(settings.redis_url)
        await _repo.init()
        projector = Projector(_kv)
        result = await projector.resync(_repo)          # Redis always reflects Postgres after a restart
        log.info("projection resynced: %s", result)
        interrupted = await _repo.fail_interrupted_runs()
        if interrupted:
            log.warning("%d eval run(s) were interrupted by a restart and marked failed", interrupted)
        app.state.settings = settings
        app.state.cp = svc = ControlPlane(_repo, projector, _kv, settings)
        from .evals import EvalRunner, HttpGateway
        _gw = gateway if gateway is not None else HttpGateway(settings.gateway_url, settings.eval_timeout_s)
        svc.runner = EvalRunner(svc, _gw)
        own_agent = agent_client is None and bool(settings.refund_agent_url)
        app.state.agent_client = agent_client if agent_client is not None else (
            httpx.AsyncClient(base_url=settings.refund_agent_url.rstrip("/"),
                              timeout=httpx.Timeout(settings.refund_agent_timeout_s, connect=3.0))
            if own_agent else None)
        yield
        if own_agent:
            await app.state.agent_client.aclose()
        await svc.runner.shutdown()
        if gateway is None:
            await _gw.close()
        await _repo.close()

    # Swagger UI lives under /api so it is reachable through the edge (nginx proxies /api/* here).
    docs = settings.api_docs
    app = FastAPI(title="Tomato Control Plane", lifespan=lifespan,
                  description="Admin API. Click **Authorize** and paste `TOMATO_ADMIN_TOKEN`.",
                  docs_url="/api/docs" if docs else None, redoc_url=None,
                  openapi_url="/api/openapi.json" if docs else None)
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
                       allow_methods=["*"], allow_headers=["*"])

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    app.include_router(admin.router)
    app.include_router(observability.router)
    app.include_router(prompts.router)
    app.include_router(evals.router)
    app.include_router(agent.router)
    if settings.eval_mode:
        app.include_router(eval_hooks.router)
    return app


app = create_app()