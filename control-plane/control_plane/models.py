"""API schemas (pydantic) with the validation rules the admin UI relies on."""
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

Policy = Literal["cheapest", "fastest", "best_quality"]


def _clean_topics(v):
    if v is None:
        return v
    return sorted({t.strip().lower() for t in v if t and t.strip()})


class TeamCreate(BaseModel):
    name: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]*$")
    policy: Policy = "cheapest"
    rpm: int = Field(60, ge=1, le=100_000)
    budget_inr: float = Field(1000, ge=0)
    token_budget: Optional[int] = Field(None, ge=0)
    blocked_topics: list[str] = []
    allowed_models: Optional[list[str]] = None
    route_policies: dict[str, Policy] = {}
    create_key: bool = True

    _topics = field_validator("blocked_topics")(_clean_topics)


class TeamUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]*$")
    policy: Optional[Policy] = None
    rpm: Optional[int] = Field(None, ge=1, le=100_000)
    budget_inr: Optional[float] = Field(None, ge=0)
    token_budget: Optional[int] = Field(None, ge=0)
    blocked_topics: Optional[list[str]] = None
    allowed_models: Optional[list[str]] = None
    route_policies: Optional[dict[str, Policy]] = None
    disabled: Optional[bool] = None

    _topics = field_validator("blocked_topics")(_clean_topics)


class KeyCreate(BaseModel):
    label: Optional[str] = Field(None, max_length=64)
    rpm: Optional[int] = Field(None, ge=1, le=100_000)


class ModelUpsert(BaseModel):
    provider: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_-]+$")
    inr_per_1m_input: float = Field(ge=0)
    inr_per_1m_output: float = Field(ge=0)
    quality: int = Field(ge=0, le=100)
    default_latency_ms: int = Field(gt=0)
    enabled: bool = True


class EvalTeamIn(BaseModel):
    rpm: Optional[int] = Field(None, ge=1)
    budget_inr: Optional[float] = Field(None, ge=0)
    blocked_topics: Optional[list[str]] = None

    _topics = field_validator("blocked_topics")(_clean_topics)