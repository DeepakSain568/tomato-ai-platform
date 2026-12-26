"""Model catalog: which models exist, which provider serves them, their price and quality.

PRICES AND QUALITY SCORES BELOW ARE PLACEHOLDERS. Before relying on ₹ accounting, set them
from each provider's current pricing page (converted to INR) via TOMATO_MODELS_JSON.
Also verify the model IDs are current for your provider accounts.
"""
import json
from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class ModelSpec:
    name: str                 # name clients may request, also sent upstream
    provider: str             # must match a provider name (and the chaos header)
    inr_per_1m_input: float
    inr_per_1m_output: float
    quality: int              # 0-100, used by the best_quality policy (set from your evals)
    default_latency_ms: int   # seed for the fastest policy until real latency is observed

    def cost_inr(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (prompt_tokens * self.inr_per_1m_input + completion_tokens * self.inr_per_1m_output) / 1_000_000

    def to_dict(self) -> dict:
        return asdict(self)


DEFAULT_MODELS = [
    ModelSpec("gpt-4o-mini", "openai", 15, 60, 70, 700),
    ModelSpec("gpt-4o", "openai", 250, 1000, 88, 900),
    ModelSpec("claude-haiku-4-5", "anthropic", 85, 420, 78, 800),
    ModelSpec("claude-sonnet-4-5", "anthropic", 255, 1275, 92, 1100),
]


def load_catalog(models_json: str, available_providers: set[str]) -> list[ModelSpec]:
    models = [ModelSpec(**m) for m in json.loads(models_json)] if models_json else list(DEFAULT_MODELS)
    return [m for m in models if m.provider in available_providers]
