"""Vector indexes for semantic cache entries. Every search is confined to one (team, scope):
scope = hash of everything in the request except the final user message (see response_cache.py),
plus `numsig` (the numbers/IDs in the message) which must match exactly."""
import asyncio
import json
import logging
import re
import time
from collections import OrderedDict
from typing import Callable, Optional

from .embedder import cosine

log = logging.getLogger("tomato.cache")


class MemoryVectorIndex:
    """Per-process index for tests and single-process dev. Bounded; oldest entries are evicted."""

    def __init__(self, clock: Callable[[], float] = time.time, max_entries: int = 10_000):
        self.clock, self.max_entries = clock, max_entries
        self._rows: OrderedDict[int, tuple] = OrderedDict()
        self._seq = 0

    async def init(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def search(self, team_id: str, scope: str, numsig: str, vec: list[float]) -> Optional[tuple[dict, float]]:
        now, best = self.clock(), None
        for row_id, (t, s, n, v, entry, exp) in list(self._rows.items()):
            if exp <= now:
                del self._rows[row_id]
                continue
            if t == team_id and s == scope and n == numsig:
                sim = cosine(vec, v)
                if best is None or sim > best[1]:
                    best = (entry, sim)
        return best

    async def add(self, team_id: str, scope: str, numsig: str, vec: list[float], entry: dict, ttl_s: int) -> None:
        self._seq += 1
        self._rows[self._seq] = (team_id, scope, numsig, vec, entry, self.clock() + ttl_s)
        while len(self._rows) > self.max_entries:
            self._rows.popitem(last=False)

    async def prune(self) -> int:
        now = self.clock()
        dead = [k for k, r in self._rows.items() if r[5] <= now]
        for k in dead:
            del self._rows[k]
        return len(dead)


class PgVectorIndex:
    """pgvector, cosine distance. One table per embedder+dimension so different embedders never mix.

    Every lookup is confined to one (team, scope, numsig) group, which is small (same context, same
    numbers), so the btree index finds the group and distances are computed exactly within it. An ANN
    index (HNSW) would only post-filter across all teams and could miss the best match.

    The gateway creates its own table on startup. All statements carry a short timeout: the
    cache is fail-open, a slow or unavailable database means a cache miss, never a failed request.
    """

    def __init__(self, dsn: str, embedder_name: str, dim: int):
        self.dsn, self.dim = dsn, dim
        self.table = "semantic_cache_" + re.sub(r"[^a-z0-9_]", "_", embedder_name.lower()) + f"_{dim}"
        self.pool = None

    async def init(self) -> None:
        import asyncpg
        self.pool = await asyncpg.create_pool(self.dsn, min_size=1, max_size=10, command_timeout=5)
        t = self.table
        async with self.pool.acquire() as c:
            async with c.transaction():
                await c.execute("SELECT pg_advisory_xact_lock(424243)")
                await c.execute("CREATE EXTENSION IF NOT EXISTS vector")
                await c.execute(f"""
                    CREATE TABLE IF NOT EXISTS {t} (
                        id          BIGSERIAL PRIMARY KEY,
                        team_id     TEXT NOT NULL,
                        scope_hash  TEXT NOT NULL,
                        numsig      TEXT NOT NULL DEFAULT '',
                        embedding   vector({self.dim}) NOT NULL,
                        entry       JSONB NOT NULL,
                        created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                        expires_at  TIMESTAMPTZ NOT NULL)""")
                await c.execute(f"CREATE INDEX IF NOT EXISTS {t}_scope_idx ON {t} (team_id, scope_hash, numsig)")
                await c.execute(f"CREATE INDEX IF NOT EXISTS {t}_exp_idx ON {t} (expires_at)")

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()

    @staticmethod
    def _lit(vec: list[float]) -> str:
        return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

    async def search(self, team_id, scope, numsig, vec):
        row = await self.pool.fetchrow(
            f"""SELECT entry, 1 - (embedding <=> $1::text::vector) AS sim FROM {self.table}
                WHERE team_id = $2 AND scope_hash = $3 AND numsig = $4 AND expires_at > now()
                ORDER BY embedding <=> $1::text::vector LIMIT 1""",
            self._lit(vec), team_id, scope, numsig)
        if row is None:
            return None
        entry = row["entry"]
        return (json.loads(entry) if isinstance(entry, str) else entry), float(row["sim"])

    async def add(self, team_id, scope, numsig, vec, entry, ttl_s):
        await self.pool.execute(
            f"""INSERT INTO {self.table} (team_id, scope_hash, numsig, embedding, entry, expires_at)
                VALUES ($1, $2, $3, $4::text::vector, $5::jsonb, now() + make_interval(secs => $6))""",
            team_id, scope, numsig, self._lit(vec), json.dumps(entry), float(ttl_s))

    async def prune(self) -> int:
        res = await self.pool.execute(f"DELETE FROM {self.table} WHERE expires_at < now()")
        return int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0


async def prune_loop(index, every_s: float = 600.0) -> None:
    while True:
        await asyncio.sleep(every_s)
        try:
            n = await index.prune()
            if n:
                log.info("semantic cache: pruned %d expired entries", n)
        except Exception as e:  # noqa: BLE001
            log.warning("semantic cache prune failed: %s", type(e).__name__)
