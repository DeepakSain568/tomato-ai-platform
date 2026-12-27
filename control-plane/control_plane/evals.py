"""Eval runner (Phase 5).

A run = one prompt version x one dataset. Every case goes through the *real gateway* (same routing,
guardrails, PII redaction, schema validation and budgets as production traffic) using a short-lived API key
created for the run and revoked when it ends. Eval requests carry `X-Tomato-Source: eval` (labelled in
traces) and `X-Tomato-Cache: bypass` (a cached answer would hide the effect of a prompt change).

Eval calls are billed to the team like any other traffic.

Checks (all must pass for a case to pass; score = passed checks / checks):
  contains / not_contains / equals / regex   on the output text (case-insensitive unless case_sensitive)
  json_valid / json_schema / json_path        on the output parsed as JSON (```json fences tolerated)
  status                                      expected HTTP status (e.g. 400 for a blocked-topic case);
                                              without it, a case implicitly requires HTTP 200
  max_latency_ms / max_cost_inr               client-measured latency, gateway-reported cost
  llm_judge                                   a model grades the output against a rubric (JSON verdict)
"""
import asyncio
import json
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Protocol

log = logging.getLogger("tomato.evals")
MAX_OUTPUT_CHARS = 20_000
_MISSING = object()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------------ gateway client

@dataclass
class GatewayResponse:
    status: int
    headers: dict          # lower-case names
    data: Optional[dict]


class Gateway(Protocol):
    async def chat(self, body: dict, headers: dict) -> GatewayResponse: ...


class HttpGateway:
    def __init__(self, base_url: str, timeout_s: float = 120.0):
        import httpx
        self.client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s)

    async def chat(self, body: dict, headers: dict) -> GatewayResponse:
        r = await self.client.post("/v1/chat/completions", json=body, headers=headers)
        try:
            data = r.json()
        except ValueError:
            data = None
        return GatewayResponse(r.status_code, {k.lower(): v for k, v in r.headers.items()}, data)

    async def close(self) -> None:
        await self.client.aclose()


# ------------------------------------------------------------------ checks

def parse_json(text: str):
    t = (text or "").strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", t, re.S | re.I)
    if m:
        t = m.group(1)
    try:
        return json.loads(t)
    except (ValueError, TypeError):
        return _MISSING


def json_path(obj, path: str):
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.lstrip("-").isdigit() and -len(cur) <= int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return _MISSING
    return cur


def _fold(s: str, case_sensitive: bool) -> str:
    return s if case_sensitive else s.casefold()


def check_one(chk: dict, out: dict) -> dict:
    """Deterministic checks. `out`: {"status", "text", "latency_ms", "cost_inr"}. llm_judge is async (below)."""
    t, text = chk["type"], out["text"] or ""
    cs = chk.get("case_sensitive", False)
    ok, detail = False, ""
    if t == "contains":
        ok = _fold(chk["value"], cs) in _fold(text, cs)
    elif t == "not_contains":
        ok = _fold(chk["value"], cs) not in _fold(text, cs)
    elif t == "equals":
        ok = _fold(text.strip(), cs) == _fold(chk["value"].strip(), cs)
    elif t == "regex":
        ok = re.search(chk["value"], text, 0 if cs else re.I) is not None
    elif t in ("json_valid", "json_schema", "json_path"):
        obj = parse_json(text)
        if obj is _MISSING:
            detail = "output is not JSON"
        elif t == "json_valid":
            ok = True
        elif t == "json_schema":
            from jsonschema import Draft202012Validator
            errs = sorted(Draft202012Validator(chk["json_schema"]).iter_errors(obj), key=lambda e: list(e.path))
            ok = not errs
            detail = "; ".join(f"{'/'.join(map(str, e.path)) or '$'}: {e.message}" for e in errs[:3])
        else:
            got = json_path(obj, chk["path"])
            ok = got is not _MISSING and got == chk.get("value")
            detail = "path not found" if got is _MISSING else f"got {json.dumps(got, ensure_ascii=False)[:200]}"
    elif t == "status":
        ok = out["status"] == chk["value"]
        detail = f"got HTTP {out['status']}"
    elif t == "max_latency_ms":
        ok = out["latency_ms"] is not None and out["latency_ms"] <= chk["value"]
        detail = f"{out['latency_ms']:.0f} ms" if out["latency_ms"] is not None else ""
    elif t == "max_cost_inr":
        ok = out["cost_inr"] <= chk["value"]
        detail = f"₹{out['cost_inr']:.6f}"
    return {"type": t, "passed": bool(ok), "detail": detail}


JUDGE_SYSTEM = ("You are a strict evaluator. Grade the RESPONSE against the RUBRIC only. "
                "Reply with JSON: {\"pass\": true|false, \"reason\": \"one sentence\"}.")
JUDGE_FORMAT = {"type": "json_schema", "json_schema": {"name": "verdict", "schema": {
    "type": "object", "required": ["pass", "reason"],
    "properties": {"pass": {"type": "boolean"}, "reason": {"type": "string"}}}}}


def judge_body(chk: dict, case_input: str, output: str) -> dict:
    user = f"RUBRIC:\n{chk['rubric']}\n\nINPUT:\n{case_input[:8000]}\n\nRESPONSE:\n{output[:8000]}"
    return {"model": chk.get("model") or "auto", "temperature": 0, "response_format": JUDGE_FORMAT,
            "messages": [{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": user}]}


# ------------------------------------------------------------------ summaries

def percentile(vals: list[float], p: float) -> Optional[float]:
    v = sorted(x for x in vals if x is not None)
    if not v:
        return None
    pos = p * (len(v) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return round(v[lo] + (v[hi] - v[lo]) * (pos - lo), 2)


def summarize(results: list[dict]) -> dict:
    n = len(results)
    passed = sum(r["passed"] for r in results)
    errored = sum(1 for r in results if r.get("error"))
    by_check: dict[str, dict] = {}
    for r in results:
        for c in r["checks"]:
            b = by_check.setdefault(c["type"], {"passed": 0, "total": 0})
            b["total"] += 1
            b["passed"] += c["passed"]
    lat = [r["latency_ms"] for r in results if r.get("latency_ms") is not None]
    return {"cases": n, "passed": passed, "failed": n - passed, "errored": errored,
            "pass_rate": round(passed / n, 4) if n else 0.0,
            "avg_score": round(sum(r["score"] for r in results) / n, 4) if n else 0.0,
            "p50_latency_ms": percentile(lat, .5), "p95_latency_ms": percentile(lat, .95),
            "cost_inr": round(sum(r["cost_inr"] for r in results), 6),
            "tokens": sum(r["tokens"] for r in results), "by_check": by_check}


def compare_runs(a: dict, ra: list[dict], b: dict, rb: list[dict]) -> dict:
    """a = baseline, b = candidate. Cases are matched by id."""
    ia, ib = {r["case_id"]: r for r in ra}, {r["case_id"]: r for r in rb}
    rows, counts = [], {"regressed": 0, "fixed": 0, "still_passing": 0, "still_failing": 0, "only_in_one": 0}
    for cid in sorted(set(ia) | set(ib), key=lambda c: (ia.get(c) or ib.get(c))["idx"]):
        x, y = ia.get(cid), ib.get(cid)
        if x is None or y is None:
            change = "only_in_one"
        elif x["passed"] and not y["passed"]:
            change = "regressed"
        elif not x["passed"] and y["passed"]:
            change = "fixed"
        else:
            change = "still_passing" if x["passed"] else "still_failing"
        counts[change] += 1
        rows.append({"case_id": cid, "change": change,
                     "a": None if x is None else {k: x[k] for k in ("passed", "score", "output", "latency_ms")},
                     "b": None if y is None else {k: y[k] for k in ("passed", "score", "output", "latency_ms")}})
    sa, sb = a.get("summary") or {}, b.get("summary") or {}
    delta = {k: (round(sb[k] - sa[k], 4) if sa.get(k) is not None and sb.get(k) is not None else None)
             for k in ("pass_rate", "avg_score", "p50_latency_ms", "p95_latency_ms", "cost_inr")}
    return {"a": a, "b": b, "counts": counts, "delta": delta, "cases": rows,
            "same_dataset": a["dataset_id"] == b["dataset_id"]}


# ------------------------------------------------------------------ runner

class EvalRunner:
    def __init__(self, svc, gateway: Gateway, max_retries_429: int = 4, sleep=asyncio.sleep):
        self.svc, self.gateway, self.max_retries_429, self.sleep = svc, gateway, max_retries_429, sleep
        self.tasks: dict[str, asyncio.Task] = {}
        self.stopping = False

    def start(self, run: dict) -> None:
        task = asyncio.get_running_loop().create_task(self._run(run))
        self.tasks[run["id"]] = task
        task.add_done_callback(lambda _t, rid=run["id"]: self.tasks.pop(rid, None))

    def cancel(self, run_id: str) -> bool:
        task = self.tasks.get(run_id)
        if task is None:
            return False
        task.cancel()
        return True

    async def shutdown(self) -> None:
        self.stopping = True
        for t in list(self.tasks.values()):
            t.cancel()
        if self.tasks:
            await asyncio.gather(*list(self.tasks.values()), return_exceptions=True)

    async def _run(self, run: dict) -> None:
        repo, rid = self.svc.repo, run["id"]
        key = None
        try:
            await repo.update_run(rid, {"status": "running", "started_at": now_iso()})
            dataset = await repo.get_dataset(run["dataset_id"])
            key = await self.svc.create_key(run["team_id"], {"label": f"eval {rid}"}, actor="eval-runner")
            sem = asyncio.Semaphore(run.get("concurrency") or 4)

            async def one(idx: int, case: dict):
                async with sem:
                    res = await self._case(run, key["api_key"], idx, case)
                    await repo.insert_result({"run_id": rid, **res})
                    return res

            results = await asyncio.gather(*(one(i, c) for i, c in enumerate(dataset["cases"])))
            await repo.update_run(rid, {"status": "completed", "summary": summarize(list(results)),
                                        "finished_at": now_iso()})
        except asyncio.CancelledError:
            done = await repo.list_results(rid)
            await repo.update_run(rid, {
                "status": "failed" if self.stopping else "cancelled", "summary": summarize(done) if done else {},
                "finished_at": now_iso(),
                "error": "interrupted: control plane shutting down" if self.stopping else "cancelled"})
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("eval run %s failed", rid)
            await repo.update_run(rid, {"status": "failed", "error": f"{type(e).__name__}: {e}"[:500],
                                        "finished_at": now_iso()})
        finally:
            if key is not None:
                try:
                    await self.svc.revoke_key(key["id"], actor="eval-runner")
                except Exception:  # noqa: BLE001
                    log.warning("could not revoke eval key %s", key["id"])

    def _headers(self, run: dict, api_key: str) -> dict:
        return {"Authorization": f"Bearer {api_key}", "X-Tomato-Cache": "bypass", "X-Tomato-Source": "eval",
                "X-Tomato-Eval-Run": run["id"]}

    async def _call(self, body: dict, headers: dict) -> tuple[GatewayResponse, float]:
        for attempt in range(self.max_retries_429 + 1):
            t0 = time.perf_counter()
            resp = await self.gateway.chat(body, headers)
            ms = (time.perf_counter() - t0) * 1000
            code = ((resp.data or {}).get("error") or {}).get("code") if isinstance(resp.data, dict) else None
            if resp.status == 429 and code == "rpm_limit_exceeded" and attempt < self.max_retries_429:
                await self.sleep(min(float(resp.headers.get("retry-after") or 1), 10.0))
                continue
            return resp, ms
        return resp, ms

    async def _case(self, run: dict, api_key: str, idx: int, case: dict) -> dict:
        body = {"prompt": {"name": run["prompt_name"], "version": run["prompt_version"],
                           "variables": case.get("variables") or {}},
                "messages": case.get("messages") or []}
        if run.get("model"):
            body["model"] = run["model"]
        headers = self._headers(run, api_key)
        res = {"case_id": case["id"], "idx": idx, "passed": False, "score": 0.0, "http_status": None, "output": None,
               "checks": [], "latency_ms": None, "cost_inr": 0.0, "tokens": 0, "trace_id": None, "error": None}
        try:
            resp, ms = await self._call(body, headers)
        except Exception as e:  # noqa: BLE001  (gateway unreachable)
            res["error"] = f"gateway request failed: {type(e).__name__}"
            res["checks"] = [{"type": "request", "passed": False, "detail": res["error"]}]
            return res
        data = resp.data if isinstance(resp.data, dict) else {}
        if resp.status == 200:
            text = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        else:
            text = (data.get("error") or {}).get("message") or ""
            if resp.status >= 500:
                res["error"] = f"HTTP {resp.status}: {text}"[:500]
        usage = data.get("usage") or {}
        res.update(http_status=resp.status, output=text[:MAX_OUTPUT_CHARS], latency_ms=round(ms, 2),
                   cost_inr=_float(resp.headers.get("x-tomato-cost-inr")), tokens=int(usage.get("total_tokens") or 0),
                   trace_id=resp.headers.get("x-tomato-trace-id"))
        out = {"status": resp.status, "text": text, "latency_ms": ms, "cost_inr": res["cost_inr"]}
        checks = list(case["checks"])
        if not any(c["type"] == "status" for c in checks):
            checks.insert(0, {"type": "status", "value": 200})
        results = []
        for chk in checks:
            if chk["type"] == "llm_judge":
                results.append(await self._judge(chk, case, text, headers, res))
            else:
                results.append(check_one(chk, out))
        res["checks"] = results
        res["score"] = round(sum(c["passed"] for c in results) / len(results), 4)
        res["passed"] = all(c["passed"] for c in results)
        return res

    async def _judge(self, chk: dict, case: dict, output: str, headers: dict, res: dict) -> dict:
        case_input = json.dumps({"variables": case.get("variables") or {}, "messages": case.get("messages") or []},
                                ensure_ascii=False)
        try:
            resp, _ = await self._call(judge_body(chk, case_input, output), headers)
        except Exception as e:  # noqa: BLE001
            return {"type": "llm_judge", "passed": False, "detail": f"judge request failed: {type(e).__name__}"}
        res["cost_inr"] = round(res["cost_inr"] + _float(resp.headers.get("x-tomato-cost-inr")), 6)
        data = resp.data if isinstance(resp.data, dict) else {}
        if resp.status != 200:
            return {"type": "llm_judge", "passed": False, "detail": f"judge HTTP {resp.status}"}
        verdict = parse_json((((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or "")
        if not isinstance(verdict, dict) or not isinstance(verdict.get("pass"), bool):
            return {"type": "llm_judge", "passed": False, "detail": "judge did not return a verdict"}
        return {"type": "llm_judge", "passed": verdict["pass"], "detail": str(verdict.get("reason", ""))[:300]}


def _float(v) -> float:
    try:
        x = float(v)
        return x if math.isfinite(x) else 0.0
    except (TypeError, ValueError):
        return 0.0