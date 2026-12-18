import asyncio
import time
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final

from pydantic import TypeAdapter

from litellm._logging import verbose_proxy_logger
from litellm._uuid import uuid
from litellm.caching.redis_cache import RedisCache
from litellm.proxy.observability.forwarding_quality import HEARTBEAT, RETENTION, WINDOW, Metric, Unit, Window, summarize
from litellm.proxy.observability.routing_stats import RoutingStatsRedis, RoutingStatsStore

_FIELDS: Final = TypeAdapter(Mapping[str, int])
_WRITE: Final = """
if ARGV[1] == '' then
    redis.call('HSET', KEYS[1], ARGV[2], 1)
elseif redis.call('SADD', KEYS[2], ARGV[1]) == 1 then
    redis.call('HINCRBY', KEYS[1], ARGV[2], 1)
    redis.call('EXPIREAT', KEYS[2], ARGV[3])
end
redis.call('EXPIREAT', KEYS[1], ARGV[3])
"""


@dataclass(frozen=True, slots=True)
class Event:
    identifier: str
    timestamp: float
    metric: Metric


def bucket(timestamp: float) -> int:
    return int(timestamp // WINDOW) * WINDOW


class Store:
    def __init__(self, client: RoutingStatsRedis, namespace: str, workers: int) -> None:
        self.client: Final = client
        self.namespace: Final = namespace
        self.workers: Final = workers

    def _key(self, start: int) -> str:
        return f"{self.namespace}:{{{start}}}"

    async def write(self, start: int, field: str, identifier: str = "") -> None:
        key: Final = self._key(start)
        await self.client.eval(_WRITE, 2, key, f"{key}:ids", identifier, field, start + WINDOW + RETENTION)

    async def record(self, event: Event) -> None:
        await self.write(bucket(event.timestamp), event.metric.model_dump_json(), event.identifier)

    async def read(self, start: int, now: float) -> Window:
        fields: Final = _FIELDS.validate_python(await self.client.hgetall(self._key(start)))
        return summarize(start, now, fields, self.workers)


class Collector:
    def __init__(self, cache: RedisCache, workers: int) -> None:
        self.legacy: Final = RoutingStatsStore(cache)
        self.store: Final = Store(
            self.legacy.async_client(), cache.check_and_fix_namespace("litellm:forwarding:v1"), workers
        )
        self.worker: Final = uuid.uuid4().hex
        self.requests: Final[asyncio.Queue[Event]] = asyncio.Queue(maxsize=8192)
        self.attempts: Final[asyncio.Queue[Event]] = asyncio.Queue(maxsize=8192)
        self.gaps: frozenset[tuple[int, str]] = frozenset()

    def _mark_gap(self, event: Event) -> None:
        self.gaps = self.gaps | {(bucket(event.timestamp), f"gap:{event.metric.unit}")}

    def publish(self, event: Event) -> None:
        queue: Final = self.requests if event.metric.unit == "request" else self.attempts
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            self._mark_gap(event)

    async def _consume(self, queue: asyncio.Queue[Event]) -> None:
        while True:
            await self._consume_one(await queue.get())
            queue.task_done()

    async def _consume_one(self, event: Event) -> None:
        try:
            await RoutingStatsStore.retry(lambda: self.store.record(event))
        except Exception:  # noqa: BLE001  # telemetry failures mark a coverage gap without stopping collection
            self._mark_gap(event)
            verbose_proxy_logger.warning("Forwarding quality write failed")

    async def _heartbeat(self, unit: Unit, queue: asyncio.Queue[Event]) -> None:
        await asyncio.sleep(HEARTBEAT - time.time() % HEARTBEAT)
        while True:
            await self._heartbeat_interval(time.time(), unit, queue)

    async def _heartbeat_interval(self, started: float, unit: Unit, queue: asyncio.Queue[Event]) -> None:
        await asyncio.sleep(HEARTBEAT - started % HEARTBEAT)
        await queue.join()
        try:
            for gap in self.gaps:
                if gap[1] != f"gap:{unit}":
                    continue
                await self.store.write(*gap)
                self.gaps = self.gaps - {gap}
            slot: Final = int(started % WINDOW // HEARTBEAT)
            if started % HEARTBEAT < 5 and time.time() - started < HEARTBEAT + 5:
                await self.store.write(bucket(started), f"hb:{unit}:{slot}:{self.worker}")
        except Exception:  # noqa: BLE001  # failed heartbeats must not stop future coverage checks
            verbose_proxy_logger.warning("Forwarding quality heartbeat failed")

    @asynccontextmanager
    async def run(self) -> AsyncGenerator[None]:
        tasks: Final = (
            asyncio.create_task(self._consume(self.requests)),
            asyncio.create_task(self._consume(self.attempts)),
            asyncio.create_task(self._heartbeat("request", self.requests)),
            asyncio.create_task(self._heartbeat("attempt", self.attempts)),
        )
        try:
            yield
        finally:
            try:
                await asyncio.wait_for(asyncio.gather(self.requests.join(), self.attempts.join()), timeout=3)
            except TimeoutError:
                verbose_proxy_logger.warning("Forwarding quality shutdown before queue drained")
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
