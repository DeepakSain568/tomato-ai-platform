"""Control plane: `uvicorn control_plane.main:app`. Owns Postgres; projects config to Redis."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import admin, eval_hooks
from .config import Settings
from .projection import Projector
from .service import ControlPlane

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("tomato.control_plane")


def create_app(settings: Settings | None = None, repo=None, kv=None) -> FastAPI:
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
        app.state.settings = settings
        app.state.cp = ControlPlane(_repo, projector, _kv, settings)
        yield
        await _repo.close()

    app = FastAPI(title="Tomato Control Plane", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
                       allow_methods=["*"], allow_headers=["*"])

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    app.include_router(admin.router)
    if settings.eval_mode:
        app.include_router(eval_hooks.router)
    return app


app = create_app()