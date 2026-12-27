"""Trace rows, filters and dashboard statistics shared by both repositories.

Definitions used everywhere (UI, API, SQL):
  errors    = platform failures: HTTP 5xx, or a stream that broke mid-way (status stream_error)
  rejected  = HTTP 4xx decided by policy or the client: rate_limited, blocked, budget_exceeded,
              client_error, schema_validation_failed
  latency percentiles = successful requests only; overhead percentiles exclude cache hits
  cache_hit_rate = cache hits / successful requests
  source    = api | eval | shadow. Dashboard stats exclude shadow traces (they are not client traffic);
              eval traffic is real gateway traffic and is included (filter it in the traces explorer).
"""
import math
from datetime import datetime, timezone
from typing import Optional

# window -> (seconds, bucket seconds)
WINDOWS = {"1h": (3600, 300), "24h": (86400, 3600), "7d": (7 * 86400, 6 * 3600)}

COLUMNS = ("trace_id", "ts", "team_id", "status", "http_status", "requested_model", "provider", "model",
           "policy", "route", "stream", "fallback", "cache_hit", "cache_type", "latency_ms", "provider_ms",
           "overhead_ms", "prompt_tokens", "completion_tokens", "cost_inr", "cost_saved_inr", "source", "shadow_of",
           "prompt_name", "prompt_version", "detail")
DETAIL_KEYS = ("attempts", "pii", "input_preview", "output_preview", "schema", "schema_errors", "blocked_topic",
               "cache", "cache_similarity", "cache_stored", "prompt", "eval_run", "shadowed", "similarity",
               "exact_match", "json_match", "primary")
SOURCES = ("api", "eval", "shadow")
SUMMARY_COLUMNS = tuple(c for c in COLUMNS if c != "detail")
FILTERS = ("team_id", "status", "provider", "model", "cache_hit", "source", "shadow_of", "prompt_name", "since",
           "before")


class BadTrace(ValueError):
    pass


def _f(v) -> Optional[float]:
    if v is None:
        return None
    x = float(v)
    return x if math.isfinite(x) else None


def to_row(event: dict) -> dict:
    """Validates and flattens one gateway trace event. Raises BadTrace for poison messages."""
    if not isinstance(event, dict):
        raise BadTrace("event is not an object")
    tid, ts, status = event.get("trace_id"), event.get("ts"), event.get("status")
    if not isinstance(tid, str) or not tid or len(tid) > 64:
        raise BadTrace("missing trace_id")
    if not isinstance(status, str) or not status:
        raise BadTrace("missing status")
    try:
        ts = float(ts)
        if not math.isfinite(ts):
            raise ValueError
    except (TypeError, ValueError):
        raise BadTrace("bad ts") from None
    prompt = event.get("prompt")
    try:
        return {
            "trace_id": tid, "ts": ts, "team_id": event.get("team_id"), "status": status[:64],
            "http_status": int(event["http_status"]) if event.get("http_status") is not None else None,
            "requested_model": _s(event.get("requested_model")), "provider": _s(event.get("provider")),
            "model": _s(event.get("model")), "policy": _s(event.get("policy")), "route": _s(event.get("route")),
            "stream": bool(event.get("stream")), "fallback": bool(event.get("fallback")),
            "cache_hit": bool(event.get("cache_hit")), "cache_type": _s(event.get("cache_type")),
            "latency_ms": _f(event.get("latency_ms")), "provider_ms": _f(event.get("provider_ms")),
            "overhead_ms": _f(event.get("overhead_ms")),
            "prompt_tokens": int(event.get("prompt_tokens") or 0),
            "completion_tokens": int(event.get("completion_tokens") or 0),
            "cost_inr": _f(event.get("cost_inr")) or 0.0, "cost_saved_inr": _f(event.get("cost_saved_inr")) or 0.0,
            "source": event.get("source") if event.get("source") in SOURCES else "api",
            "shadow_of": _s(event.get("shadow_of")),
            "prompt_name": _s(prompt.get("name")) if isinstance(prompt, dict) else None,
            "prompt_version": _int(prompt.get("version")) if isinstance(prompt, dict) else None,
            "detail": {k: event[k] for k in DETAIL_KEYS if k in event},
        }
    except (TypeError, ValueError) as e:
        raise BadTrace(f"bad field: {e}") from None


def _int(v) -> Optional[int]:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _s(v) -> Optional[str]:
    return None if v is None else str(v)[:200]


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def parse_ts(v) -> Optional[float]:
    """Accepts epoch seconds or ISO-8601 (as sent by the UI's cursor)."""
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        pass
    d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def is_error(r: dict) -> bool:
    return (r.get("http_status") or 0) >= 500 or r["status"] == "stream_error"


def is_rejected(r: dict) -> bool:
    return 400 <= (r.get("http_status") or 0) < 500


def percentile(values: list[float], p: float) -> Optional[float]:
    """Same as Postgres percentile_cont (linear interpolation)."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    pos = p * (len(vals) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)


def fill_buckets(rows: list[dict], since: float, until: float, bucket_s: int) -> list[dict]:
    """Returns one point per bucket in [since, until), zeros where there was no traffic."""
    by = {int(r["bucket"]): r for r in rows}
    start = int(since // bucket_s) * bucket_s
    out = []
    for b in range(start, int(until) + 1, bucket_s):
        r = by.get(b, {})
        out.append({"t": iso(b), "requests": int(r.get("requests") or 0), "errors": int(r.get("errors") or 0),
                    "cache_hits": int(r.get("cache_hits") or 0), "cost_inr": round(float(r.get("cost_inr") or 0), 6),
                    "p95_latency_ms": _round(r.get("p95_latency_ms"))})
    return out


def _round(v, n=2):
    return None if v is None else round(float(v), n)


def finish_totals(t: dict) -> dict:
    req, ok = int(t.get("requests") or 0), int(t.get("success") or 0)
    out = {k: int(t.get(k) or 0) for k in ("requests", "success", "errors", "rejected", "cache_hits", "fallbacks",
                                          "tokens")}
    out.update(cost_inr=round(float(t.get("cost_inr") or 0), 6),
               cost_saved_inr=round(float(t.get("cost_saved_inr") or 0), 6),
               error_rate=round(out["errors"] / req, 4) if req else 0.0,
               cache_hit_rate=round(out["cache_hits"] / ok, 4) if ok else 0.0,
               **{k: _round(t.get(k)) for k in ("p50_latency_ms", "p95_latency_ms", "p99_latency_ms",
                                                 "p50_overhead_ms", "p95_overhead_ms")})
    return out


def memory_stats(rows: list[dict], since: float, until: float, bucket_s: int) -> dict:
    """Reference implementation (MemoryRepo). PostgresRepo computes the same numbers in SQL."""
    ok = [r for r in rows if r["status"] == "success"]

    def agg(rs):
        okr = [r for r in rs if r["status"] == "success"]
        return {"requests": len(rs), "success": len(okr), "errors": sum(map(is_error, rs)),
                "rejected": sum(map(is_rejected, rs)), "cache_hits": sum(r["cache_hit"] for r in rs),
                "fallbacks": sum(r["fallback"] for r in rs),
                "tokens": sum(r["prompt_tokens"] + r["completion_tokens"] for r in rs),
                "cost_inr": sum(r["cost_inr"] for r in rs), "cost_saved_inr": sum(r["cost_saved_inr"] for r in rs)}

    totals = agg(rows)
    lat = [r["latency_ms"] for r in ok]
    over = [r["overhead_ms"] for r in ok if not r["cache_hit"]]
    totals.update(p50_latency_ms=percentile(lat, .5), p95_latency_ms=percentile(lat, .95),
                  p99_latency_ms=percentile(lat, .99), p50_overhead_ms=percentile(over, .5),
                  p95_overhead_ms=percentile(over, .95))

    buckets: dict[int, list] = {}
    for r in rows:
        buckets.setdefault(int(r["ts"] // bucket_s) * bucket_s, []).append(r)
    series = [{"bucket": b, **agg(rs),
               "p95_latency_ms": percentile([r["latency_ms"] for r in rs if r["status"] == "success"], .95)}
              for b, rs in buckets.items()]

    def group(keyf):
        g: dict = {}
        for r in rows:
            g.setdefault(keyf(r), []).append(r)
        return g

    by_model = []
    for (prov, model), rs in group(lambda r: (r["provider"], r["model"])).items():
        if model is None:
            continue
        a = agg(rs)
        by_model.append({"provider": prov, "model": model, "requests": a["requests"], "errors": a["errors"],
                         "cache_hits": a["cache_hits"], "tokens": a["tokens"], "cost_inr": a["cost_inr"],
                         "p95_latency_ms": percentile([r["latency_ms"] for r in rs if r["status"] == "success"], .95)})
    by_team = []
    for team_id, rs in group(lambda r: r["team_id"]).items():
        a = agg(rs)
        by_team.append({"team_id": team_id, **{k: a[k] for k in ("requests", "errors", "rejected", "cache_hits",
                                                                 "cost_inr", "cost_saved_inr", "tokens")}})
    by_status = [{"status": s, "count": len(rs)} for s, rs in group(lambda r: r["status"]).items()]
    return {"totals": totals, "series": series, "by_model": by_model, "by_team": by_team, "by_status": by_status}


def shape_stats(raw: dict, since: float, until: float, bucket_s: int) -> dict:
    """Final API shape (both repos return `raw` in the same form)."""
    r6 = lambda v: round(float(v or 0), 6)   # noqa: E731
    return {
        "since": iso(since), "until": iso(until), "bucket_s": bucket_s,
        "totals": finish_totals(raw["totals"]),
        "series": fill_buckets(raw["series"], since, until, bucket_s),
        "by_model": sorted(({**m, "cost_inr": r6(m["cost_inr"]), "p95_latency_ms": _round(m["p95_latency_ms"]),
                             "requests": int(m["requests"]), "errors": int(m["errors"]),
                             "cache_hits": int(m["cache_hits"]), "tokens": int(m["tokens"] or 0)}
                            for m in raw["by_model"]), key=lambda m: -m["requests"]),
        "by_team": sorted(({**t, "cost_inr": r6(t["cost_inr"]), "cost_saved_inr": r6(t["cost_saved_inr"]),
                            **{k: int(t[k] or 0) for k in ("requests", "errors", "rejected", "cache_hits", "tokens")}}
                           for t in raw["by_team"]), key=lambda t: -t["cost_inr"]),
        "by_status": sorted(({"status": s["status"], "count": int(s["count"])} for s in raw["by_status"]),
                            key=lambda s: -s["count"]),
    }


def public(row: dict, with_detail: bool) -> dict:
    out = {k: row.get(k) for k in (COLUMNS if with_detail else SUMMARY_COLUMNS)}
    if isinstance(out["ts"], (int, float)):
        out["ts"] = iso(out["ts"])
    return out


# ---------------------------------------------------------------- shadow report (Phase 6)

def memory_shadow(rows: list[dict]) -> list[dict]:
    """rows: shadow traces in the window. Grouped by (primary model, shadow model); same numbers as the SQL."""
    groups: dict = {}
    for r in rows:
        prim = (r.get("detail") or {}).get("primary") or {}
        groups.setdefault((prim.get("model"), r["model"]), []).append(r)
    out = []
    for (pm, sm), rs in groups.items():
        ok = [r for r in rs if r["status"] == "success"]
        det = [(r.get("detail") or {}) for r in ok]
        jm = [d["json_match"] for d in det if d.get("json_match") is not None]
        prim = [((r.get("detail") or {}).get("primary") or {}) for r in rs]
        out.append({
            "primary_model": pm, "shadow_model": sm, "samples": len(rs), "shadow_success": len(ok),
            "avg_similarity": _mean([d.get("similarity") for d in det]),
            "exact_match_rate": _mean([1.0 if d.get("exact_match") else 0.0 for d in det]),
            "json_match_rate": _mean([1.0 if x else 0.0 for x in jm]), "json_compared": len(jm),
            "shadow_p50_ms": percentile([r["provider_ms"] for r in ok], .5),
            "shadow_p95_ms": percentile([r["provider_ms"] for r in ok], .95),
            "primary_p50_ms": percentile([p.get("provider_ms") for p in prim], .5),
            "primary_p95_ms": percentile([p.get("provider_ms") for p in prim], .95),
            "shadow_avg_cost_inr": _mean([r["cost_inr"] for r in ok]),
            "primary_avg_cost_inr": _mean([p.get("cost_inr") for p in prim]),
            "shadow_cost_inr": sum(r["cost_inr"] for r in rs),
        })
    return out


def _mean(vals):
    v = [float(x) for x in vals if x is not None]
    return sum(v) / len(v) if v else None


def shape_shadow(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        samples, ok = int(r["samples"]), int(r["shadow_success"])
        row = {"primary_model": r["primary_model"], "shadow_model": r["shadow_model"], "samples": samples,
               "shadow_success": ok, "shadow_error_rate": round(1 - ok / samples, 4) if samples else 0.0,
               "json_compared": int(r.get("json_compared") or 0),
               "shadow_cost_inr": round(float(r.get("shadow_cost_inr") or 0), 6)}
        for k in ("avg_similarity", "exact_match_rate", "json_match_rate"):
            row[k] = _round(r.get(k), 4)
        for k in ("shadow_p50_ms", "shadow_p95_ms", "primary_p50_ms", "primary_p95_ms"):
            row[k] = _round(r.get(k))
        for k in ("shadow_avg_cost_inr", "primary_avg_cost_inr"):
            row[k] = _round(r.get(k), 6)
        out.append(row)
    return sorted(out, key=lambda x: -x["samples"])