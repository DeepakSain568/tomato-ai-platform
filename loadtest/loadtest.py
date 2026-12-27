#!/usr/bin/env python3
"""Open-loop load test for the Tomato gateway (Phase 6).

Requests are *scheduled* at a fixed arrival rate (not "send the next one when the last returns"), so a slow
gateway shows up as higher latency instead of silently lowering the load (no coordinated omission).

Measures, per request: end-to-end latency, time to first byte (streaming), and gateway overhead from the
gateway's `Server-Timing: provider;dur=..., gateway;dur=...` header (non-streaming responses).

  python loadtest/loadtest.py --base http://localhost:8080 --key tmt_... --rps 200 --duration 30
  python loadtest/loadtest.py ... --stream                 # SSE: reports TTFB too
  python loadtest/loadtest.py ... --max-p95-overhead-ms 25 # exit 1 if the gate fails (CI)

For a clean overhead measurement run the gateway with TOMATO_MOCK_PROVIDERS=openai,anthropic and a fixed
TOMATO_MOCK_LATENCY_MS, and give the test team a high RPM and budget. Requests use unique text, so the
response cache (if enabled for the team) does not short-circuit them; pass --repeat to measure cache hits.
"""
import argparse
import asyncio
import json
import math
import re
import sys
import time
import uuid
from collections import Counter

import httpx

TIMING = re.compile(r"(\w+);dur=([\d.]+)")


def pct(vals, p):
    v = sorted(vals)
    if not v:
        return None
    k = p * (len(v) - 1)
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


class Stats:
    def __init__(self):
        self.status = Counter()
        self.latency, self.ttfb, self.overhead, self.provider = [], [], [], []
        self.errors = Counter()
        self.cache = Counter()
        self.skipped = 0


async def one(client, args, stats, i, record):
    text = "What is your refund policy?" if args.repeat else f"[{uuid.uuid4().hex[:8]}] {args.text}"
    body = {"model": args.model, "messages": [{"role": "user", "content": text}]}
    if args.prompt:
        body = {"prompt": {"name": args.prompt, "variables": json.loads(args.variables)}, "messages": body["messages"]}
    if args.stream:
        body["stream"] = True
    t0 = time.perf_counter()
    try:
        if args.stream:
            async with client.stream("POST", "/v1/chat/completions", json=body) as r:
                first = None
                async for line in r.aiter_lines():
                    if first is None and line.startswith("data: "):
                        first = time.perf_counter()
                end = time.perf_counter()
                status, headers = r.status_code, r.headers
        else:
            r = await client.post("/v1/chat/completions", json=body)
            end, first, status, headers = time.perf_counter(), None, r.status_code, r.headers
    except Exception as e:  # noqa: BLE001
        if record:
            stats.errors[type(e).__name__] += 1
        return
    if not record:
        return
    stats.status[status] += 1
    stats.cache[headers.get("x-tomato-cache", "-")] += 1
    if status == 200:
        stats.latency.append((end - t0) * 1000)
        if first is not None:
            stats.ttfb.append((first - t0) * 1000)
        t = dict((k, float(v)) for k, v in TIMING.findall(headers.get("server-timing", "")))
        if "gateway" in t:
            stats.overhead.append(t["gateway"])
            stats.provider.append(t.get("provider", 0.0))


async def main(args) -> int:
    limits = httpx.Limits(max_connections=args.max_inflight, max_keepalive_connections=args.max_inflight)
    headers = {"Authorization": f"Bearer {args.key}"}
    stats = Stats()
    async with httpx.AsyncClient(base_url=args.base.rstrip("/"), headers=headers, limits=limits,
                                 timeout=args.timeout) as client:
        tasks, inflight = set(), [0]

        async def wrapped(i, record):
            inflight[0] += 1
            try:
                await one(client, args, stats, i, record)
            finally:
                inflight[0] -= 1

        total_s = args.warmup + args.duration
        n = int(total_s * args.rps)
        start = time.perf_counter()
        for i in range(n):
            due = start + i / args.rps
            delay = due - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            record = (i / args.rps) >= args.warmup
            if inflight[0] >= args.max_inflight:
                if record:
                    stats.skipped += 1          # client-side saturation: reported, never hidden
                continue
            t = asyncio.create_task(wrapped(i, record))
            tasks.add(t)
            t.add_done_callback(tasks.discard)
        sent_window = time.perf_counter() - start - args.warmup
        await asyncio.gather(*tasks)

    ok = stats.status.get(200, 0)
    done = sum(stats.status.values()) + sum(stats.errors.values())
    r2 = lambda v: None if v is None else round(v, 2)  # noqa: E731
    report = {
        "config": {k: getattr(args, k) for k in ("base", "rps", "duration", "warmup", "stream", "model", "max_inflight",
                                                 "repeat", "prompt")},
        "requests": done, "achieved_rps": round(done / max(sent_window, 1e-9), 1), "ok": ok,
        "status": dict(stats.status), "transport_errors": dict(stats.errors), "skipped_client_saturated": stats.skipped,
        "cache": dict(stats.cache),
        "latency_ms": {f"p{q}": r2(pct(stats.latency, q / 100)) for q in (50, 90, 95, 99)} | {"max": r2(max(stats.latency, default=None) if stats.latency else None)},
        "ttfb_ms": {f"p{q}": r2(pct(stats.ttfb, q / 100)) for q in (50, 95, 99)} if stats.ttfb else None,
        "gateway_overhead_ms": {f"p{q}": r2(pct(stats.overhead, q / 100)) for q in (50, 90, 95, 99)}
        if stats.overhead else None,
        "provider_ms_p50": r2(pct(stats.provider, .5)),
    }
    print(json.dumps(report, indent=2))
    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(report, f, indent=2)
    rc = 0
    err_rate = 1 - ok / done if done else 1.0
    if args.max_error_rate is not None and err_rate > args.max_error_rate:
        print(f"FAIL: error rate {err_rate:.2%} > {args.max_error_rate:.2%}", file=sys.stderr)
        rc = 1
    if args.max_p95_overhead_ms is not None:
        p95 = (report["gateway_overhead_ms"] or {}).get("p95")
        if p95 is None or p95 > args.max_p95_overhead_ms:
            print(f"FAIL: p95 gateway overhead {p95} ms > {args.max_p95_overhead_ms} ms", file=sys.stderr)
            rc = 1
    return rc


def parse():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://localhost:8080")
    ap.add_argument("--key", required=True, help="team API key (give the team a high RPM and budget)")
    ap.add_argument("--rps", type=float, default=50)
    ap.add_argument("--duration", type=float, default=30, help="measured seconds")
    ap.add_argument("--warmup", type=float, default=5, help="seconds sent but not measured")
    ap.add_argument("--stream", action="store_true")
    ap.add_argument("--model", default="auto")
    ap.add_argument("--text", default="Where is my refund for order 1234?")
    ap.add_argument("--prompt", help="use a registry prompt by name (production label)")
    ap.add_argument("--variables", default="{}", help="JSON variables for --prompt")
    ap.add_argument("--repeat", action="store_true", help="identical text every time (cache-hit test)")
    ap.add_argument("--max-inflight", type=int, default=500)
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--json-out")
    ap.add_argument("--max-p95-overhead-ms", type=float)
    ap.add_argument("--max-error-rate", type=float)
    a = ap.parse_args()
    if a.rps <= 0 or a.duration <= 0 or a.warmup < 0 or a.max_inflight < 1:
        ap.error("rps and duration must be > 0, warmup >= 0, max-inflight >= 1")
    return a


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse())))