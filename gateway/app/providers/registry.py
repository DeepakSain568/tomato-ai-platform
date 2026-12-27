"""Builds the provider map. Its keys are the names accepted by X-Tomato-Chaos and
returned by GET /api/eval/providers."""
import httpx

from ..config import Settings
from .anthropic_adapter import AnthropicProvider
from .base import Provider
from .mock_adapter import MockProvider
from .openai_adapter import OpenAIProvider


def build_providers(settings: Settings, client: httpx.AsyncClient) -> dict[str, Provider]:
    providers: dict[str, Provider] = {}
    for name in filter(None, (n.strip() for n in settings.mock_providers.split(","))):
        providers[name] = MockProvider(name, latency_s=settings.mock_latency_ms / 1000)
    if settings.openai_api_key and "openai" not in providers:
        providers["openai"] = OpenAIProvider(settings.openai_api_key, settings.openai_base_url, client)
    if settings.anthropic_api_key and "anthropic" not in providers:
        providers["anthropic"] = AnthropicProvider(settings.anthropic_api_key, settings.anthropic_base_url, client)
    return providers