"""JSON output validation with exactly one automatic repair retry.

Clients use the standard OpenAI field:
  response_format = {"type": "json_schema", "json_schema": {"name": ..., "schema": {...}}}
  response_format = {"type": "json_object"}
The gateway validates the final assistant message; if it is not valid JSON or violates the
schema, it re-asks the model once with the validation errors, then validates again.
"""
import json
import re
from dataclasses import dataclass
from typing import Any, Optional

from jsonschema import FormatChecker
from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for

MAX_ERRORS = 5


@dataclass
class SchemaSpec:
    kind: str                       # "json_object" | "json_schema"
    name: str = "response"
    schema: Optional[dict] = None

    def validator(self):
        cls = validator_for(self.schema)
        return cls(self.schema, format_checker=FormatChecker())


def parse_response_format(rf: Any) -> Optional[SchemaSpec]:
    """Returns None when no validation is requested. Raises ValueError for malformed input."""
    if not rf:
        return None
    if not isinstance(rf, dict):
        raise ValueError("response_format must be an object")
    kind = rf.get("type")
    if kind in (None, "text"):
        return None
    if kind == "json_object":
        return SchemaSpec("json_object")
    if kind == "json_schema":
        js = rf.get("json_schema") or {}
        schema = js.get("schema")
        if not isinstance(schema, dict):
            raise ValueError("response_format.json_schema.schema must be a JSON Schema object")
        try:
            validator_for(schema).check_schema(schema)
        except SchemaError as e:
            raise ValueError(f"invalid JSON Schema: {e.message}") from e
        return SchemaSpec("json_schema", js.get("name") or "response", schema)
    raise ValueError(f"unsupported response_format.type '{kind}'")


_FENCE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?(.*?)\n?\s*```\s*$", re.S)


def extract_json(text: Optional[str]) -> tuple[Any, Optional[str]]:
    """Parse model output as JSON, tolerating ```json fences and leading/trailing prose."""
    if text is None or not text.strip():
        return None, "response is empty"
    candidate = text.strip()
    m = _FENCE.match(candidate)
    if m:
        candidate = m.group(1).strip()
    try:
        return json.loads(candidate), None
    except json.JSONDecodeError as e:
        first_err = f"not valid JSON: {e.msg} at line {e.lineno} column {e.colno}"
    starts = [i for i in (candidate.find("{"), candidate.find("[")) if i >= 0]
    if starts:
        start = min(starts)
        end = max(candidate.rfind("}"), candidate.rfind("]"))
        if end > start:
            try:
                return json.loads(candidate[start:end + 1]), None
            except json.JSONDecodeError:
                pass
    return None, first_err


def validate(spec: SchemaSpec, text: Optional[str]) -> tuple[Any, list[str]]:
    obj, err = extract_json(text)
    if err:
        return None, [err]
    if spec.kind == "json_object":
        return (obj, []) if isinstance(obj, dict) else (None, ["top-level value must be a JSON object"])
    errors = sorted(spec.validator().iter_errors(obj), key=lambda e: list(e.absolute_path))
    msgs = [f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}" for e in errors[:MAX_ERRORS]]
    return (obj, []) if not msgs else (None, msgs)


def instruction(spec: SchemaSpec) -> str:
    """System instruction for providers without native structured output (e.g. Anthropic)."""
    if spec.kind == "json_object":
        return "Respond with a single valid JSON object only. No prose, no markdown code fences."
    return ("Respond with a single JSON value only (no prose, no markdown code fences) that validates against "
            f"this JSON Schema named '{spec.name}':\n{json.dumps(spec.schema, separators=(',', ':'))}")


def repair_request(body: dict, bad_output: Optional[str], errors: list[str], spec: SchemaSpec) -> dict:
    """Original conversation + the invalid answer + one corrective user turn."""
    fix = ("Your previous reply was rejected because it is not valid against the required output format:\n- "
           + "\n- ".join(errors)
           + "\nReturn ONLY the corrected JSON. Do not apologise, explain, or wrap it in code fences.")
    if spec.kind == "json_schema":
        fix += f"\nRequired JSON Schema:\n{json.dumps(spec.schema, separators=(',', ':'))}"
    out = dict(body)
    out["messages"] = list(body["messages"]) + [
        {"role": "assistant", "content": bad_output or ""},
        {"role": "user", "content": fix},
    ]
    out.pop("stream", None)
    out.pop("stream_options", None)
    return out