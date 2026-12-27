"""Trace worker: Redis stream `tomato:traces` -> Postgres `traces`.

    python -m control_plane.trace_worker        (docker compose service `trace-worker`)

* Consumer group (`XREADGROUP`), so several workers can share the load and a restart loses nothing.
* At-least-once: a batch is ACKed only after it is committed; replays are harmless because rows are
  keyed by trace_id (ON CONFLICT DO NOTHING).
* On start a worker first re-reads its own un-ACKed messages; every 30 s it also claims messages
  that another (dead) worker left pending for more than 60 s (`XAUTOCLAIM`).
* Poison messages (unparseable / invalid) go to `tomato:traces:dlq` and are ACKed.
* If Postgres is down nothing is ACKed; the worker backs off and retries. The gateway is unaffected:
  it only appends to the stream (capped at ~100k entries).
* Deletes traces older than TOMATO_TRACE_RETENTION_DAYS once an hour.
* Publishes a heartbeat to Redis (`tomato:trace_worker:heartbeat`) that the dashboard shows.
"""
import asyncio
import json
import logging
import os
import signal
import socket
import time
from collections import deque
from typing import Optional

from .traces import BadTrace, to_row

log = logging.getLogger("tomato.trace_worker")
HEARTBEAT_KEY = "tomato:trace_worker:heartbeat"


class RedisStreamSource:
    def __init__(self, url: str, stream: str, group: str, consumer: str, claim_idle_ms: int = 60_000):
        import redis.asyncio as redis
        self.r = redis.from_url(url, decode_responses=True)
        self.stream, self.group, self.consumer, self.claim_idle_ms = stream, group, consumer, claim_idle_ms
        self._own_pending = True
        self._last_claim = 0.0

    async def init(self) -> None:
        from redis.exceptions import ResponseError
        try:
            # id "0": also ingest traces the gateway published before the first worker ever ran
            await self.r.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise

    async def read(self, count: int, block_ms: int) -> list[tuple[str, Optional[dict]]]:
        if self._own_pending:                      # messages this consumer read but never ACKed
            res = await self.r.xreadgroup(self.group, self.consumer, {self.stream: "0"}, count=count)
            msgs = res[0][1] if res else []
            if msgs:
                return msgs
            self._own_pending = False
        if time.monotonic() - self._last_claim > 30:
            self._last_claim = time.monotonic()
            claimed = await self.r.xautoclaim(self.stream, self.group, self.consumer,
                                              min_idle_time=self.claim_idle_ms, start_id="0-0", count=count)
            msgs = claimed[1] if claimed else []
            if msgs:
                return msgs
        res = await self.r.xreadgroup(self.group, self.consumer, {self.stream: ">"}, count=count, block=block_ms)
        return res[0][1] if res else []

    async def ack(self, ids: list[str]) -> None:
        if ids:
            await self.r.xack(self.stream, self.group, *ids)

    async def dead_letter(self, msg_id: str, fields, reason: str) -> None:
        await self.r.xadd(self.stream + ":dlq", {"id": msg_id, "reason": reason[:200],
                                                 "raw": json.dumps(fields, default=str)[:10_000]},
                          maxlen=10_000, approximate=True)

    async def heartbeat(self, data: dict) -> None:
        await self.r.set(HEARTBEAT_KEY, json.dumps(data), ex=60)

    def after_failure(self) -> None:
        self._own_pending = True                   # re-read what we could not commit

    async def close(self) -> None:
        await self.r.aclose()


class MemoryStreamSource:
    """Reads the gateway MemoryStore's stream (tests / single-process dev)."""

    def __init__(self, store, stream: str = "tomato:traces"):
        self.store, self.stream = store, stream
        self.pending: dict[str, dict] = {}
        self.dlq: list[tuple] = []
        self.beat: Optional[dict] = None
        self._seq = 0

    async def init(self):
        pass

    async def read(self, count, block_ms):
        if self.pending:
            return [(i, {"event": f}) for i, f in list(self.pending.items())[:count]]
        q: deque = self.store.streams[self.stream]
        out = []
        while q and len(out) < count:
            self._seq += 1
            ev = q.popleft()
            mid = f"{self._seq}-0"
            self.pending[mid] = json.dumps(ev) if isinstance(ev, dict) else ev
            out.append((mid, {"event": self.pending[mid]}))
        return out

    async def ack(self, ids):
        for i in ids:
            self.pending.pop(i, None)

    async def dead_letter(self, msg_id, fields, reason):
        self.dlq.append((msg_id, fields, reason))

    async def heartbeat(self, data):
        self.beat = data

    def after_failure(self):
        pass

    async def close(self):
        pass


class TraceWorker:
    def __init__(self, source, repo, batch: int = 500, block_ms: int = 2000, retention_days: float = 14,
                 clock=time.time, sleep=asyncio.sleep):
        self.source, self.repo, self.batch, self.block_ms = source, repo, batch, block_ms
        self.retention_s = retention_days * 86400
        self.clock, self.sleep = clock, sleep
        self.stats = {"ingested": 0, "dead_lettered": 0, "failed_batches": 0, "last_error": None,
                      "started_at": clock()}
        self._last_prune = 0.0

    async def run_once(self) -> int:
        """Reads one batch, commits it, ACKs it. Returns the number of messages handled."""
        msgs = await self.source.read(self.batch, self.block_ms)
        if not msgs:
            return 0
        rows, ok_ids = {}, []
        for msg_id, fields in msgs:
            try:
                if not fields or "event" not in fields:
                    raise BadTrace("no event field")
                row = to_row(json.loads(fields["event"]))
                rows[row["trace_id"]] = row                    # de-dup within the batch
                ok_ids.append(msg_id)
            except (BadTrace, json.JSONDecodeError, TypeError) as e:
                await self.source.dead_letter(msg_id, fields, str(e))
                await self.source.ack([msg_id])
                self.stats["dead_lettered"] += 1
        try:
            await self.repo.insert_traces(list(rows.values()))
        except Exception as e:  # noqa: BLE001  (leave un-ACKed; retried after backoff)
            self.stats["failed_batches"] += 1
            self.stats["last_error"] = f"{type(e).__name__}: {e}"[:300]
            self.source.after_failure()
            raise
        await self.source.ack(ok_ids)
        self.stats["ingested"] += len(rows)
        return len(msgs)

    async def maybe_prune(self) -> Optional[int]:
        now = self.clock()
        if now - self._last_prune < 3600:
            return None
        self._last_prune = now
        n = await self.repo.prune_traces(now - self.retention_s)
        if n:
            log.info("pruned %d traces older than retention", n)
        return n

    async def beat(self) -> None:
        try:
            await self.source.heartbeat({"ts": self.clock(), "host": socket.gethostname(), **self.stats})
        except Exception:  # noqa: BLE001
            pass

    async def run(self, stop: asyncio.Event) -> None:
        backoff, last_beat = 0.5, 0.0
        while not stop.is_set():
            try:
                await self.run_once()
                await self.maybe_prune()
                backoff = 0.5
            except Exception as e:  # noqa: BLE001
                log.warning("trace batch failed (%s); retrying in %.1fs", type(e).__name__, backoff)
                await self.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            if self.clock() - last_beat > 5:
                last_beat = self.clock()
                await self.beat()


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    from .repo.postgres import PostgresRepo
    dsn, url = os.environ["DATABASE_URL"], os.environ["REDIS_URL"]
    repo = PostgresRepo(dsn)
    for attempt in range(30):                      # Postgres may still be starting
        try:
            await repo.init()
            break
        except Exception as e:  # noqa: BLE001
            log.info("waiting for Postgres (%s)", type(e).__name__)
            await asyncio.sleep(min(2 ** attempt * 0.2, 5))
    else:
        raise SystemExit("Postgres unavailable")
    source = RedisStreamSource(url, os.getenv("TOMATO_TRACE_STREAM", "tomato:traces"),
                               os.getenv("TOMATO_TRACE_GROUP", "trace-writers"),
                               os.getenv("HOSTNAME") or socket.gethostname())
    await source.init()
    worker = TraceWorker(source, repo, batch=int(os.getenv("TOMATO_TRACE_BATCH", "500")),
                         retention_days=float(os.getenv("TOMATO_TRACE_RETENTION_DAYS", "14")))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    log.info("trace worker started")
    await worker.run(stop)
    await source.close()
    await repo.close()


if __name__ == "__main__":
    asyncio.run(main())