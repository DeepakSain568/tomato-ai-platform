"""Prompt registry helpers (Phase 5): template variables, rendering (same rules as the gateway's
app/prompts.py, checked by a parity test) and validation of version payloads."""
import json
import re

VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
PARAM_RULES = {  # name -> (type, min, max)
    "temperature": (float, 0.0, 2.0), "top_p": (float, 0.0, 1.0), "max_tokens": (int, 1, 200_000),
    "presence_penalty": (float, -2.0, 2.0), "frequency_penalty": (float, -2.0, 2.0), "seed": (int, 0, 2**31 - 1),
}


def variable_names(messages: list[dict]) -> list[str]:
    return sorted({v for m in messages for v in VAR.findall(m.get("content") or "")})


def _text(v) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def render(messages: list[dict], variables: dict) -> list[dict]:
    missing = [v for v in variable_names(messages) if v not in variables]
    if missing:
        raise ValueError("Missing prompt variables: " + ", ".join(missing))
    return [{"role": m["role"], "content": VAR.sub(lambda g: _text(variables[g.group(1)]), m["content"])}
            for m in messages]


def check_params(params: dict) -> dict:
    out = {}
    for k, v in (params or {}).items():
        if k == "stop":
            if not (isinstance(v, str) or (isinstance(v, list) and len(v) <= 4 and all(isinstance(s, str) for s in v))):
                raise ValueError("params.stop must be a string or a list of up to 4 strings")
            out[k] = v
            continue
        if k not in PARAM_RULES:
            raise ValueError(f"Unsupported param '{k}' (allowed: {', '.join(sorted([*PARAM_RULES, 'stop']))})")
        typ, lo, hi = PARAM_RULES[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or (typ is int and int(v) != v):
            raise ValueError(f"params.{k} must be a {'whole ' if typ is int else ''}number")
        if not lo <= v <= hi:
            raise ValueError(f"params.{k} must be between {lo} and {hi}")
        out[k] = typ(v)
    return out


def check_response_format(rf):
    """Same accepted shapes as the gateway: json_object, or json_schema with a valid JSON Schema."""
    if rf is None:
        return None
    if not isinstance(rf, dict) or rf.get("type") not in ("json_object", "json_schema", "text"):
        raise ValueError("response_format.type must be json_object, json_schema or text")
    if rf["type"] == "text":
        return None
    if rf["type"] == "json_schema":
        js = rf.get("json_schema")
        if not isinstance(js, dict) or not isinstance(js.get("schema"), dict):
            raise ValueError("response_format.json_schema.schema must be an object")
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import SchemaError
        try:
            Draft202012Validator.check_schema(js["schema"])
        except SchemaError as e:
            raise ValueError(f"response_format schema is invalid: {e.message}") from None
        if not js.get("name"):
            rf = {**rf, "json_schema": {**js, "name": "output"}}
    return rf


def gateway_head(prompt: dict, labels: dict, latest: int | None) -> dict:
    return {"id": prompt["id"], "name": prompt["name"], "labels": labels, "latest": latest}


def gateway_version(v: dict) -> dict:
    return {k: v.get(k) for k in ("version", "messages", "model", "params", "response_format")}