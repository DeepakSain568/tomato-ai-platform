"""Control plane with the in-memory repo. Its Redis projection target is the *gateway's*
MemoryStore, so integration tests exercise the real control plane -> Redis -> gateway path."""
import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings as GatewaySettings
from app.main import create_app as create_gateway
from app.store import MemoryStore
from control_plane.config import Settings
from control_plane.main import create_app
from control_plane.repo.memory import MemoryRepo

def _gateway_helpers():
    """Load gateway/tests/conftest.py under a distinct module name (it has the fake upstreams)."""
    import importlib.util
    import pathlib
    import sys
    if "gw_helpers" not in sys.modules:
        path = pathlib.Path(__file__).resolve().parents[2] / "gateway" / "tests" / "conftest.py"
        spec = importlib.util.spec_from_file_location("gw_helpers", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["gw_helpers"] = mod
        spec.loader.exec_module(mod)
    return sys.modules["gw_helpers"]


ADMIN = {"Authorization": "Bearer test-admin"}


class StoreKV:
    """Adapts the gateway MemoryStore to the control plane's kv interface."""
    def __init__(self, store):
        self.s = store

    async def get(self, k): return await self.s.get(k)
    async def set(self, k, v, ttl=None): await self.s.set(k, v, ttl)
    async def delete(self, *k): await self.s.delete(*k)
    async def incr(self, k, ttl=None): return await self.s.incr(k, ttl or 10**9)


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def cp(store):
    s = Settings()
    s.admin_token, s.eval_mode, s.fallback_providers = "test-admin", True, "openai,anthropic"
    s.database_url = s.redis_url = ""
    with TestClient(create_app(s, repo=MemoryRepo(), kv=StoreKV(store))) as c:
        yield c


@pytest.fixture
def gateway(store):
    up = _gateway_helpers().FakeUpstreams()
    s = GatewaySettings()
    s.eval_mode, s.redis_url, s.mock_providers, s.models_json, s.bootstrap_teams_json = True, "", "", "", ""
    s.openai_api_key, s.anthropic_api_key = "sk", "ak"
    s.openai_base_url, s.anthropic_base_url = "https://api.openai.com/v1", "https://api.anthropic.com"
    s.config_poll_s, s.backoff_base_s = 0.02, 0.0
    app = create_gateway(s, store=store, transport=httpx.MockTransport(up.handler))
    with TestClient(app) as c:
        c.upstream = up
        yield c