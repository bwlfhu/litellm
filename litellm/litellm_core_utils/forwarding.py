from collections.abc import AsyncIterator, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final, Protocol, TypeAlias

import httpx
from pydantic import TypeAdapter, ValidationError


@dataclass(frozen=True, slots=True)
class Deployment:
    model: str
    channel: str | None
    identifier: str
    api_base: str = ""


class Observation(Protocol):
    def sent(self, deployment: Deployment) -> None: ...
    def received(self, status: int, stream: "StreamEnd | None") -> None: ...
    def native_pending(self, deployment: Deployment) -> None: ...
    def native_received(self, deployment: Deployment, status: int) -> None: ...
    def native_retry(self) -> None: ...
    def failed(self, error: Exception) -> None: ...


observation: Final[ContextVar[Observation | None]] = ContextVar("forwarding_observation", default=None)
_selected: Final[ContextVar[Deployment | None]] = ContextVar("forwarding_deployment", default=None)
_ENDPOINTS: Final = ("/chat/completions", "/responses", "/messages", ":generateContent", ":streamGenerateContent")
_Hooks: TypeAlias = Mapping[str, list[Callable[..., object]]]
_EVENT: Final = TypeAdapter(Mapping[str, object])
_TERMINAL_TYPES: Final = (
    b"response.completed",
    b"response.incomplete",
    b"response.failed",
    b"response.cancelled",
    b"message_stop",
    b'"error"',
)


def selected(model: object, channel: object, identifier: object, api_base: object) -> None:
    if observation.get() is not None:
        _selected.set(
            Deployment(
                model,
                channel if isinstance(channel, str) and channel else None,
                str(identifier),
                api_base if isinstance(api_base, str) else "",
            )
            if isinstance(model, str) and identifier is not None
            else None
        )


class StreamEnd:
    def __init__(self, path: str = "") -> None:
        self._terminal: Final = (
            "response.completed"
            if path.endswith("/responses")
            else "message_stop"
            if path.endswith("/messages")
            else "[DONE]"
        )
        self.complete = False
        self.error = False
        self._tail = b""

    @property
    def interrupted(self) -> bool:
        return self.error or not self.complete

    def feed(self, data: bytes) -> None:
        *lines, tail = (self._tail + data).split(b"\n")
        self._tail = tail[-65536:]
        for line in lines:
            self._line(line)

    def _line(self, line: bytes) -> None:
        if line.startswith(b"event:") and line[6:].strip() in (
            b"error",
            b"response.failed",
            b"response.cancelled",
            b"response.incomplete",
        ):
            self.error = True
            return
        if not line.startswith(b"data:"):
            return
        payload: Final = line[5:].strip()
        if payload == b"[DONE]":
            if self._terminal == "[DONE]":
                self.complete = True
            return
        if not any(marker in payload for marker in _TERMINAL_TYPES):
            return
        try:
            event: Final = _EVENT.validate_json(payload)
        except ValidationError:
            return
        kind: Final = event.get("type")
        if kind == self._terminal:
            self.complete = True
        if (
            kind in ("error", "response.failed", "response.cancelled", "response.incomplete")
            or event.get("error") is not None
        ):
            self.error = True


class _ObservedStream(httpx.AsyncByteStream):
    def __init__(self, source: httpx.AsyncByteStream, end: StreamEnd) -> None:
        self.source: Final = source
        self.end: Final = end

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self.source:
            self.end.feed(chunk)
            yield chunk

    async def aclose(self) -> None:
        await self.source.aclose()


def _inference(request: httpx.Request) -> bool:
    return request.method == "POST" and request.url.path.rstrip("/").endswith(_ENDPOINTS)


def native_pending(url: object) -> None:
    trace, target = observation.get(), _selected.get()
    if not isinstance(url, str) or not url.partition("?")[0].rstrip("/").endswith("/messages"):
        return
    if trace is not None and target is not None:
        trace.native_pending(target)


def native_received(status: int) -> None:
    trace, target = observation.get(), _selected.get()
    if trace is not None and target is not None:
        trace.native_received(target, status)


def native_retry() -> None:
    trace: Final = observation.get()
    if trace is not None:
        trace.native_retry()


async def _sent(request: httpx.Request) -> None:
    trace, target = observation.get(), _selected.get()
    if trace is not None and target is not None and _inference(request):
        trace.sent(target)


async def _received(response: httpx.Response) -> None:
    trace: Final = observation.get()
    if trace is None or _selected.get() is None or not _inference(response.request):
        return
    is_sse: Final = "text/event-stream" in response.headers.get("content-type", "")
    plain: Final = response.headers.get("content-encoding") in (None, "identity")
    known_stream: Final = is_sse and plain and response.request.url.path.rstrip("/").endswith(_ENDPOINTS[:3])
    if response.is_success and known_stream and isinstance(response.stream, httpx.AsyncByteStream):
        end: Final = StreamEnd(response.request.url.path.rstrip("/"))
        response.stream = _ObservedStream(response.stream, end)  # rebind-ok: HTTPX response hooks wrap the same stream
        trace.received(response.status_code, end)
    else:
        trace.received(response.status_code, None)


def forwarding_hooks(hooks: _Hooks | None = None) -> _Hooks:
    existing: Final = hooks or {}
    return {
        **existing,
        "request": [*existing.get("request", ()), _sent],
        "response": [*existing.get("response", ()), _received],
    }
