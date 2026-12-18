import time
from collections.abc import Callable
from typing import Final, Protocol

import openai
from pydantic import TypeAdapter
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from litellm._logging import verbose_proxy_logger
from litellm._uuid import uuid
from litellm.litellm_core_utils.forwarding import Deployment, StreamEnd, observation
from litellm.proxy.observability.forwarding_quality import (
    CANCELLED,
    INTERRUPTED,
    SUCCESS,
    UNATTRIBUTED,
    Metric,
    Result,
    caller,
    dimensions,
    rejection,
    upstream,
)
from litellm.proxy.observability.forwarding_store import Event
from litellm.proxy.observability.routing_stats import RoutingStatsStore, record_handoff

_PATHS: Final = frozenset(
    ("/chat/completions", "/v1/chat/completions", "/v1/messages", "/v1/responses", "/responses", "/openai/v1/responses")
)
_HEADERS: Final = TypeAdapter(tuple[tuple[bytes, bytes], ...])
_PATH: Final = TypeAdapter(str)


class EventSink(Protocol):
    @property
    def legacy(self) -> RoutingStatsStore | None: ...

    def publish(self, event: Event) -> None: ...


class Trace:
    def __init__(self, collector: EventSink, clock: Callable[[], float] = time.time) -> None:
        self.collector: Final = collector
        self.clock: Final = clock
        self.identifier: Final = uuid.uuid4().hex
        self.model: str | None = None
        self.routed = False
        self.streaming = False
        self.target: Deployment | None = None
        self.attempt: str | None = None
        self.native: Deployment | None = None
        self.started = 0.0
        self.status: int | None = None
        self.stream: StreamEnd | None = None
        self.failure: Result | None = None
        self.disconnected = False
        self.finished = False
        self.http_status = 0
        self.output: StreamEnd | None = None

    def sent(self, deployment: Deployment) -> None:
        if self.finished:
            return
        self._close_attempt(self._upstream())
        self.native = None
        self.attempt = uuid.uuid4().hex
        self.started = self.clock()
        self.target = deployment
        self.status = None
        self.stream = None
        self.failure = None
        if self.collector.legacy is not None:
            record_handoff(self.collector.legacy, deployment, self.attempt, self.started)

    def received(self, status: int, stream: StreamEnd | None) -> None:
        self.status = status
        self.stream = stream

    def native_pending(self, deployment: Deployment) -> None:
        self.native = deployment

    def native_received(self, deployment: Deployment, status: int) -> None:
        if self.attempt is None:
            self.sent(deployment)
            self.received(status, None)

    def native_retry(self) -> None:
        target: Final = self.native
        if not self.finished and target is not None and self.attempt is None:
            metric: Final = Metric(unit="attempt", dimensions=dimensions(target.model, target), result=UNATTRIBUTED)
            self.collector.publish(Event(uuid.uuid4().hex, self.clock(), metric))

    def _upstream(self, error: Exception | None = None) -> Result:
        if self.stream and self.stream.interrupted:
            return INTERRUPTED
        return upstream(self.status, error)

    def _close_attempt(self, result: Result) -> None:
        if self.attempt is None or self.target is None:
            return
        end: Final = self.clock()
        target: Final = self.target
        metric: Final = Metric(unit="attempt", dimensions=dimensions(target.model, target), result=result)
        self.collector.publish(Event(self.attempt, end, metric))
        if self.collector.legacy is not None:
            record_handoff(self.collector.legacy, target, self.attempt, self.started, end, result.kind == "success")
        self.attempt = None

    def failed(self, error: Exception) -> None:
        if self.finished:
            return
        refused: Final = rejection(error, self.routed)
        native: Final = self.native
        if (
            native is not None
            and self.attempt is None
            and isinstance(error, (openai.APIStatusError, openai.APIConnectionError))
        ):
            self.sent(native)
            if isinstance(error, openai.APIStatusError):
                self.received(error.status_code, None)
        if refused.stage == "router":
            self.failure = refused
        elif self.attempt is not None:
            self.failure = self._upstream(error)
            self._close_attempt(self.failure)
        elif self.failure is None:
            self.failure = refused

    def _final(self, delivered: bool) -> Result:
        if self.disconnected:
            return CANCELLED
        if delivered and 200 <= self.http_status < 300:
            if self.output is not None and self.output.interrupted:
                return INTERRUPTED
            if self.streaming and self.output is None:
                return INTERRUPTED
            return SUCCESS
        if self.failure is not None:
            return self.failure
        if self.output is not None:
            return INTERRUPTED
        if self.attempt and self.status is not None and self.status >= 400:
            return self._upstream()
        return UNATTRIBUTED

    def finish(self, *, delivered: bool) -> None:
        if self.finished:
            return
        self.finished = True
        try:
            result: Final = self._final(delivered)
            target: Final = None if result.stage in ("auth", "router", "cache") else self.target
            model: Final = self.model or (target.model if target else None)
            metric: Final = Metric(unit="request", dimensions=dimensions(model, target), result=result)
            self.collector.publish(Event(self.identifier, self.clock(), metric))
            self._close_attempt(result if result.stage in ("client", "stream") else self._upstream())
        except Exception:  # noqa: BLE001  # telemetry must not fail an inference response
            verbose_proxy_logger.warning("Forwarding quality finalization failed")


def routing(model: object, groups: frozenset[str], streaming: bool) -> None:
    trace: Final = observation.get()
    if isinstance(trace, Trace):
        trace.routed = True
        trace.streaming = streaming
        if isinstance(model, str) and model in groups:
            trace.model = model


def denied(status: str, category: str) -> None:
    trace: Final = observation.get()
    if isinstance(trace, Trace):
        trace.failure = caller(int(status), category) if status.isascii() and status.isdecimal() else UNATTRIBUTED


def mark(result: Result) -> None:
    trace: Final = observation.get()
    if isinstance(trace, Trace):
        trace.failure = result


class ForwardingMiddleware:
    def __init__(self, app: ASGIApp, collector: Callable[[], EventSink | None]) -> None:
        self.app: Final = app
        self.collector: Final = collector

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        collector: Final = self.collector()
        if collector is None or not _tracked(scope):
            await self.app(scope, receive, send)
            return
        trace: Final = Trace(collector)
        token: Final = observation.set(trace)

        async def watch_receive() -> Message:
            message: Final = await receive()
            if message["type"] == "http.disconnect" and not trace.finished:
                trace.disconnected = True
            return message

        async def watch_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                trace.http_status = message["status"]
                headers: Final = _HEADERS.validate_python(message.get("headers", ()))
                if any(
                    key.lower() == b"content-type" and b"text/event-stream" in value.lower() for key, value in headers
                ):
                    trace.output = StreamEnd(_PATH.validate_python(scope["path"]).rstrip("/"))
            try:
                await send(message)
            except (BrokenPipeError, ConnectionResetError, ClientDisconnect):
                trace.disconnected = True
                raise
            if message["type"] == "http.response.body":
                if trace.output:
                    body: Final[object] = message.get("body")
                    if isinstance(body, bytes):
                        trace.output.feed(body)
                if not message.get("more_body", False):
                    trace.finish(delivered=True)

        try:
            await self.app(scope, watch_receive, watch_send)
        except ClientDisconnect:
            trace.disconnected = True
            raise
        except Exception as error:
            trace.failed(error)
            raise
        finally:
            observation.reset(token)
            trace.finish(delivered=False)


def _tracked(scope: Scope) -> bool:
    if scope["type"] != "http" or scope["method"] != "POST":
        return False
    path: Final = _PATH.validate_python(scope["path"])
    root: Final = _PATH.validate_python(scope.get("root_path", ""))
    return path.removeprefix(root.rstrip("/")).rstrip("/") in _PATHS
