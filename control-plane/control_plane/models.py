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
    cache_enabled: bool = False
    cache_ttl_s: int = Field(3600, ge=60, le=2_592_000)
    cache_threshold: float = Field(0.92, ge=0.5, le=1.0)
    shadow_enabled: bool = False
    shadow_model: Optional[str] = None
    shadow_sample_pct: float = Field(0, ge=0, le=100)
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
    cache_enabled: Optional[bool] = None
    cache_ttl_s: Optional[int] = Field(None, ge=60, le=2_592_000)
    cache_threshold: Optional[float] = Field(None, ge=0.5, le=1.0)
    shadow_enabled: Optional[bool] = None
    shadow_model: Optional[str] = None
    shadow_sample_pct: Optional[float] = Field(None, ge=0, le=100)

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


# ---------------------------------------------------------------- Phase 5: prompts
NAME_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,63}$"


class PromptMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=50_000)


class PromptVersionIn(BaseModel):
    messages: list[PromptMessage] = Field(min_length=1, max_length=50)
    model: Optional[str] = Field(None, max_length=100)
    params: dict = {}
    response_format: Optional[dict] = None
    note: Optional[str] = Field(None, max_length=500)

    @field_validator("params")
    @classmethod
    def _params(cls, v):
        from .prompts import check_params
        return check_params(v)

    @field_validator("response_format")
    @classmethod
    def _rf(cls, v):
        from .prompts import check_response_format
        return check_response_format(v)


class PromptCreate(BaseModel):
    team_id: str
    name: str = Field(pattern=NAME_PATTERN)
    description: Optional[str] = Field(None, max_length=500)
    version: Optional[PromptVersionIn] = None


class PromptUpdate(BaseModel):
    description: Optional[str] = Field(None, max_length=500)


class LabelSet(BaseModel):
    version: int = Field(ge=1)
    force: bool = False            # skip the "production needs a completed eval" gate


class RenderIn(BaseModel):
    version: int = Field(ge=1)
    variables: dict = {}


# ---------------------------------------------------------------- Phase 5: evals
CheckType = Literal["contains", "not_contains", "equals", "regex", "json_valid", "json_schema", "json_path",
                    "status", "max_latency_ms", "max_cost_inr", "llm_judge"]


class Check(BaseModel):
    type: CheckType
    value: Optional[object] = None          # contains/not_contains/equals/regex/json_path/status/max_*
    path: Optional[str] = Field(None, max_length=200)            # json_path, e.g. "decision" or "items.0.sku"
    json_schema: Optional[dict] = None      # json_schema
    rubric: Optional[str] = Field(None, max_length=4000)         # llm_judge
    model: Optional[str] = None             # llm_judge (default: routing policy)
    case_sensitive: bool = False

    @field_validator("json_schema")
    @classmethod
    def _schema(cls, v):
        if v is not None:
            from jsonschema import Draft202012Validator
            from jsonschema.exceptions import SchemaError
            try:
                Draft202012Validator.check_schema(v)
            except SchemaError as e:
                raise ValueError(f"invalid JSON Schema: {e.message}") from None
        return v

    def model_post_init(self, _ctx) -> None:
        import re
        t = self.type
        if t in ("contains", "not_contains", "equals", "regex") and not isinstance(self.value, str):
            raise ValueError(f"'{t}' needs a string `value`")
        if t == "regex":
            try:
                re.compile(self.value)
            except re.error as e:
                raise ValueError(f"invalid regex: {e}") from None
        if t == "json_path" and not self.path:
            raise ValueError("'json_path' needs `path` (and `value` to compare)")
        if t == "json_schema" and self.json_schema is None:
            raise ValueError("'json_schema' needs `json_schema`")
        if t == "status" and not (isinstance(self.value, int) and 100 <= self.value <= 599):
            raise ValueError("'status' needs an HTTP status `value`")
        if t in ("max_latency_ms", "max_cost_inr") and (
                isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or self.value <= 0):
            raise ValueError(f"'{t}' needs a positive number `value`")
        if t == "llm_judge" and not self.rubric:
            raise ValueError("'llm_judge' needs a `rubric`")


class EvalCase(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    variables: dict = {}
    messages: list[PromptMessage] = Field(default_factory=list, max_length=50)
    checks: list[Check] = Field(min_length=1, max_length=20)
    tags: list[str] = []


class DatasetIn(BaseModel):
    team_id: str
    name: str = Field(pattern=NAME_PATTERN)
    description: Optional[str] = Field(None, max_length=500)
    cases: list[EvalCase] = Field(min_length=1, max_length=500)

    @field_validator("cases")
    @classmethod
    def _unique(cls, v):
        seen, dup = set(), set()
        for c in v:
            (dup if c.id in seen else seen).add(c.id)
        if dup:
            raise ValueError("duplicate case ids: " + ", ".join(sorted(dup)))
        return v


class DatasetUpdate(BaseModel):
    description: Optional[str] = Field(None, max_length=500)
    cases: Optional[list[EvalCase]] = Field(None, min_length=1, max_length=500)

    _unique = field_validator("cases")(DatasetIn._unique.__func__)


class EvalRunIn(BaseModel):
    prompt_id: str
    version: Optional[int] = Field(None, ge=1)
    label: Optional[str] = Field(None, pattern=NAME_PATTERN)
    dataset_id: str
    model: Optional[str] = None
    concurrency: int = Field(4, ge=1, le=16)