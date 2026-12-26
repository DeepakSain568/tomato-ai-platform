"""Fire-and-forget trace publishing. The request never waits on this: events are pushed
to a Redis Stream in a background task with a short timeout; failures are counted, not raised."""
import asyncio
import logging

log = logging.getLogger("tomato.trace")


class Tracer:
    def __init__(self, store, stream: str, timeout_s: float = 0.25):
        self.store, self.stream, self.timeout_s = store, stream, timeout_s
        self.dropped = 0
        self._tasks: set[asyncio.Task] = set()

    def emit(self, event: dict) -> None:
        task = asyncio.get_running_loop().create_task(self._publish(event))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _publish(self, event: dict) -> None:
        try:
            await asyncio.wait_for(self.store.xadd(self.stream, event), self.timeout_s)
        except Exception as e:  # noqa: BLE001
            self.dropped += 1
            log.warning("trace dropped: %s", type(e).__name__)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)