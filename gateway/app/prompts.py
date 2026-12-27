"""Prompt registry, gateway side (Phase 5). The gateway only reads what the control plane projects:

  prompt:{team_id}:{name}          JSON {"id", "name", "labels": {"production": 3, ...}, "latest": 5}
  prompt:{team_id}:{name}:v{n}     JSON {"version", "messages", "model", "params", "response_format"}

Clients reference a prompt instead of (or in front of) their own messages:

  {"prompt": {"name": "refund-agent", "label": "production", "variables": {"customer": "Asha"}},
   "messages": [{"role": "user", "content": "Where is my refund?"}]}

Rendering is a single pass of `{{ name }}` substitution: a variable value is inserted literally and is
never re-rendered, so user input cannot inject other variables. Rendering happens *before* PII redaction,
so PII inside variables is redacted like any other message text.
"""
import json
import re
import time
from typing import Optional

VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
PARAMS = ("temperature", "top_p", "max_tokens", "presence_penalty", "frequency_penalty", "stop", "seed")
MAX_VARIABLES_BYTES = 32_768


class PromptError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def variable_names(messages: list[dict]) -> list[str]:
    return sorted({v for m in messages for v in VAR.findall(m.get("content") or "")})


def _text(v) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def render_messages(messages: list[dict], variables: dict) -> list[dict]:
    missing = [v for v in variable_names(messages) if v not in variables]
    if missing:
        raise PromptError(400, "missing_prompt_variables", "Missing prompt variables: " + ", ".join(missing))
    return [{"role": m["role"], "content": VAR.sub(lambda g: _text(variables[g.group(1)]), m["content"])}
            for m in messages]


def apply_prompt(body: dict, doc: dict, variables: dict) -> dict:
    """Rendered prompt messages first, then the caller's messages. The prompt's model, params and
    response_format are defaults: anything the caller sets explicitly wins."""
    out = {k: v for k, v in body.items() if k != "prompt"}
    out["messages"] = render_messages(doc["messages"], variables) + list(body.get("messages") or [])
    if not body.get("model") and doc.get("model"):
        out["model"] = doc["model"]
    for k, v in (doc.get("params") or {}).items():
        if k in PARAMS and k not in body:
            out[k] = v
    if doc.get("response_format") and "response_format" not in body:
        out["response_format"] = doc["response_format"]
    return out


def parse_ref(ref) -> tuple[str, Optional[str], Optional[int], dict]:
    if not isinstance(ref, dict):
        raise PromptError(400, "invalid_prompt", "`prompt` must be an object: {name, label?|version?, variables?}")
    name, label, version = ref.get("name"), ref.get("label"), ref.get("version")
    variables = ref.get("variables") or {}
    if not isinstance(name, str) or not NAME.match(name):
        raise PromptError(400, "invalid_prompt", "`prompt.name` must be a registered prompt name")
    if label is not None and version is not None:
        raise PromptError(400, "invalid_prompt", "Give `prompt.label` or `prompt.version`, not both")
    if label is not None and (not isinstance(label, str) or not NAME.match(label)):
        raise PromptError(400, "invalid_prompt", "`prompt.label` is invalid")
    if version is not None and (isinstance(version, bool) or not isinstance(version, int) or version < 1):
        raise PromptError(400, "invalid_prompt", "`prompt.version` must be a positive integer")
    if not isinstance(variables, dict):
        raise PromptError(400, "invalid_prompt", "`prompt.variables` must be an object")
    if len(json.dumps(variables, ensure_ascii=False)) > MAX_VARIABLES_BYTES:
        raise PromptError(413, "prompt_variables_too_large", "`prompt.variables` is larger than 32 KB")
    return name, label, version, variables


class PromptRegistry:
    """Reads prompt projections from Redis with a short in-process cache (dropped on config:version change)."""

    def __init__(self, store, ttl_s: float = 5.0):
        self.store, self.ttl_s = store, ttl_s
        self._cache: dict[str, tuple[Optional[dict], float]] = {}

    def invalidate(self) -> None:
        self._cache.clear()

    async def _get(self, key: str) -> Optional[dict]:
        hit = self._cache.get(key)
        if hit and hit[1] > time.monotonic():
            return hit[0]
        raw = await self.store.get(key)
        doc = json.loads(raw) if raw else None
        self._cache[key] = (doc, time.monotonic() + self.ttl_s)
        return doc

    async def resolve(self, team_id: str, ref) -> tuple[dict, dict, dict]:
        """Returns (trace metadata, version document, variables)."""
        name, label, version, variables = parse_ref(ref)
        head = await self._get(f"prompt:{team_id}:{name}")
        if head is None:
            raise PromptError(404, "prompt_not_found", f"Prompt '{name}' does not exist for this team")
        if version is None:
            label = label or "production"
            version = head.get("latest") if label == "latest" else (head.get("labels") or {}).get(label)
            if version is None:
                raise PromptError(404, "prompt_label_not_found", f"Prompt '{name}' has no '{label}' label")
        doc = await self._get(f"prompt:{team_id}:{name}:v{version}")
        if doc is None:
            raise PromptError(404, "prompt_version_not_found", f"Prompt '{name}' has no version {version}")
        meta = {"name": name, "version": int(version), "label": label, "id": head.get("id")}
        return meta, doc, variables