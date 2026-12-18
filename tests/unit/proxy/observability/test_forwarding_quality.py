import asyncio
from collections import Counter
from datetime import datetime
from typing import Final

import pytest
from starlette.types import Message, Receive, Scope, Send

from litellm.litellm_core_utils.forwarding import Deployment, observation
from litellm.proxy.common_utils.proxy_rate_limit_error import SATURATION_FALLBACK_DESCRIPTOR_KEY, ProxyRateLimitError
from litellm.proxy.observability.forwarding_middleware import ForwardingMiddleware, denied, routing
from litellm.proxy.observability.forwarding_quality import (
    CANCELLED,
    GRACE,
    HEARTBEAT,
    INTERRUPTED,
    INVALID,
    SUCCESS,
    WINDOW,
    Metric,
    Report,
    Result,
    attempt_window,
    caller,
    dimensions,
    display_names,
    quality_window,
    rejection,
    request_window,
    summarize,
    upstream,
)
from litellm.proxy.observability.forwarding_store import Event, bucket
from litellm.types.router import RouterRateLimitError

_START: Final = int(datetime.fromisoformat("2026-12-17T08:00:00+08:00").timestamp())
_NOW: Final = _START + WINDOW + GRACE
_MODEL: Final = "test-model"
_TARGET: Final = Deployment(_MODEL, "test-channel", "test-deployment")
_BUDGET: Final = caller(422, "budget_exceeded")
_LEGACY_UNKNOWN: Final = Result(kind="unknown", stage="unknown", reason="unattributed")
_ROUTING: Final = rejection(RouterRateLimitError(_MODEL, 10.0, False, []), True)
_COOLDOWN: Final = rejection(
    RouterRateLimitError(_MODEL, 10.0, False, [_TARGET.identifier], model_ids=(_TARGET.identifier,)), True
)


class _Events:
    legacy: Final = None

    def __init__(self) -> None:
        self.events: tuple[Event, ...] = ()

    def publish(self, event: Event) -> None:
        self.events = (*self.events, event)


async def _receive() -> Message:
    return {"type": "http.disconnect"}


async def _send(message: Message) -> None:
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "request_kind", "attempt_kinds"),
    (
        ("cache", "success", ()),
        ("unattributed", "failure", ()),
        ("early_exit", "failure", ()),
        ("client", "excluded", ("excluded",)),
        ("auth", "excluded", ()),
        ("no_event_stream", "failure", ()),
        ("unexplained_499", "failure", ()),
        ("normal_stream", "success", ("success",)),
        ("interrupted", "failure", ("failure",)),
        ("stream_error", "failure", ("failure",)),
        ("retry", "success", ("failure", "success")),
        ("fallback", "success", ("failure", "success")),
        ("failed_fallback", "failure", ("failure", "failure")),
    ),
)
async def test_one_external_outcome_even_if_attempts_change(
    scenario: str, request_kind: str, attempt_kinds: tuple[str, ...]
) -> None:
    sink: Final = _Events()

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        trace: Final = observation.get()
        assert trace is not None
        if scenario == "auth":
            denied("401", "auth_error")
        if scenario == "no_event_stream":
            routing(_MODEL, frozenset({_MODEL}), True)
        if scenario in ("retry", "fallback", "failed_fallback"):
            trace.sent(_TARGET)
            trace.received(502, None)
            trace.failed(RuntimeError())
        if attempt_kinds:
            alternate: Final = Deployment(_MODEL, "backup", "backup-id")
            trace.sent(alternate if scenario.endswith("fallback") else _TARGET)
            trace.received(502 if scenario == "failed_fallback" else 200, None)
        streamed: Final = scenario in ("normal_stream", "interrupted", "stream_error", "client")
        status: Final = {"auth": 401, "unattributed": 401, "failed_fallback": 502, "unexplained_499": 499}.get(
            scenario, 200
        )
        headers: Final = [(b"content-type", b"text/event-stream")] if streamed else []
        await send({"type": "http.response.start", "status": status, "headers": headers})
        if scenario == "early_exit":
            return
        if scenario == "client":
            await receive()
            return
        body: Final = {
            "normal_stream": b"data: [DONE]\n\n",
            "interrupted": b'data: {"choices":[]}\n\n',
            "stream_error": b'data: {"error":{}}\n\ndata: [DONE]\n\n',
        }.get(scenario, b"{}")
        await send({"type": "http.response.body", "body": body})

    middleware: Final = ForwardingMiddleware(application, lambda: sink)
    await middleware({"type": "http", "method": "POST", "path": "/v1/chat/completions"}, _receive, _send)
    assert tuple(item.metric.result.kind for item in sink.events if item.metric.unit == "request") == (request_kind,)
    assert tuple(item.metric.result.kind for item in sink.events if item.metric.unit == "attempt") == attempt_kinds
    rows: Final = Counter(item.metric.model_dump_json() for item in sink.events)
    totals: Final = summarize(_START, _NOW, {**_heartbeats(("one",)), **rows}, 1)
    result: Final = request_window(totals, {})
    assert result.complete
    assert result.total_requests == result.successful_requests + result.failed_requests + result.excluded_requests == 1
    assert sum(row.count for row in result.failures) == result.failed_requests


@pytest.mark.asyncio
@pytest.mark.parametrize("error", (RuntimeError("unclassified"), TimeoutError(), asyncio.CancelledError()))
async def test_aborted_app_is_a_failure_without_client_disconnect(error: BaseException) -> None:
    sink: Final = _Events()

    async def abort(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200})
        raise error

    middleware: Final = ForwardingMiddleware(abort, lambda: sink)
    with pytest.raises(type(error)):
        await middleware({"type": "http", "method": "POST", "path": "/v1/messages"}, _receive, _send)
    (record,) = sink.events
    assert record.metric.unit == "request" and record.metric.result.kind == "failure"
    assert record.metric.result.reason == ("timeout" if isinstance(error, TimeoutError) else "unattributed")


def _results(*entries: tuple[Result, int]) -> dict[str, int]:
    return {
        Metric(
            unit="request",
            dimensions=dimensions(_MODEL, _TARGET if result.stage == "upstream" else None),
            result=result,
        ).model_dump_json(): count
        for result, count in entries
    }


@pytest.mark.parametrize(
    ("entries", "expected"),
    (
        (((SUCCESS, 54), (_ROUTING, 3), (_BUDGET, 66), (INVALID, 1)), (124, 57, 3, 67, 5.26)),
        (((caller(401), 40), (_BUDGET, 60)), (100, 0, 0, 100, None)),
        (
            ((caller(401), 1), (upstream(401, None), 1), (caller(429), 1), (upstream(429, None), 1), (SUCCESS, 8)),
            (12, 10, 2, 2, 20.0),
        ),
        (((SUCCESS, 32), (upstream(502, None), 66)), (98, 98, 66, 0, 67.35)),
        (((SUCCESS, 1), (INTERRUPTED, 1), (CANCELLED, 1)), (3, 2, 1, 1, 50.0)),
    ),
)
def test_window_error_rate_uses_only_eligible_external_requests(
    entries: tuple[tuple[Result, int], ...], expected: tuple[int, int, int, int, float | None]
) -> None:
    counts: Final = summarize(_START, _NOW, _results(*entries), 1).requests
    assert (counts.total, counts.valid, counts.failure, counts.excluded, counts.error_rate_pct) == expected
    assert counts.total == counts.success + counts.failure + counts.excluded
    assert {item.result.reason: item.count for item in counts.breakdown} == {
        result.reason: count for result, count in entries if result.kind != "success"
    }


def test_cooldown_is_attributed_to_model_without_attempting_deployment() -> None:
    summary: Final = summarize(_START, _NOW, _results((_COOLDOWN, 1)), 1)
    (group,) = summary.request_groups
    assert group.counts.failure == 1
    assert group.counts.breakdown[0].result.reason == "cooldown"
    assert group.dimensions.model is not None
    assert group.dimensions.channel is None
    assert group.dimensions.deployment is None
    assert summary.attempts.total == 0


@pytest.mark.parametrize(
    ("scope", "expected"),
    (
        ("api_key", "excluded"),
        ("model_per_team", "excluded"),
        (SATURATION_FALLBACK_DESCRIPTOR_KEY, "failure"),
        (None, "failure"),
    ),
)
def test_only_caller_scoped_proxy_limits_are_excluded(scope: str | None, expected: str) -> None:
    limit: Final = ProxyRateLimitError(detail="limit", descriptor_key=scope)
    assert rejection(limit, False).kind == expected


@pytest.mark.parametrize("boundary", ("2026-12-17T00:00:00+08:00", "2026-12-17T08:00:00+08:00"))
def test_ten_minute_windows_are_half_open_across_date_changes(boundary: str) -> None:
    right: Final = datetime.fromisoformat(boundary).timestamp()
    assert tuple(map(bucket, (right - 1, right, right + 60))) == (right - WINDOW, right, right)


def _heartbeats(workers: tuple[str, ...]) -> dict[str, int]:
    fields: Final = tuple(tuple(f"hb:{slot}:{worker}" for worker in workers) for slot in range(WINDOW // HEARTBEAT))
    return dict.fromkeys(sum(fields, ()), 1)


def test_unknowns_and_missing_replica_coverage_do_not_look_like_no_traffic() -> None:
    covered: Final = _heartbeats(("first", "second"))
    no_traffic: Final = summarize(_START, _NOW, covered, 2)
    assert (no_traffic.coverage, no_traffic.complete, no_traffic.requests.total) == ("complete", True, 0)
    assert no_traffic.requests.error_rate_pct is None
    assert summarize(_START, _NOW, {}, 2).coverage == "missing"
    assert summarize(_START, _NOW, _heartbeats(("first",)), 2).coverage == "partial"
    assert summarize(_START, _NOW, {**covered, "gap": 1}, 2).coverage == "partial"
    revised: Final = summarize(_START, _NOW, {**covered, **_results((_LEGACY_UNKNOWN, 1))}, 2)
    assert (revised.coverage, revised.complete, revised.requests.failure) == ("complete", True, 1)
    assert revised.requests.error_rate_pct == 100


@pytest.mark.parametrize("channel", ("EDGE", "edge-primary"))
def test_v1_window_keeps_fallback_attempts_separate_from_final_routing_failures(channel: str) -> None:
    target: Final = Deployment(_MODEL, channel, "qa-private-deployment", "https://user:secret@invalid.test")
    outcome: Final = dimensions(_MODEL, target)
    success: Final = Metric(unit="attempt", dimensions=outcome, result=SUCCESS)
    failure: Final = Metric(unit="attempt", dimensions=outcome, result=upstream(502, None))
    fields: Final = {
        **_heartbeats(("first", "second")),
        **_results((SUCCESS, 54), (_ROUTING, 3), (_BUDGET, 66), (INVALID, 1)),
        success.model_dump_json(): 54,
        failure.model_dump_json(): 1,
    }
    window: Final = summarize(_START, _NOW, fields, 2)
    names: Final = display_names(frozenset({_MODEL}), frozenset({channel}))
    report: Final = Report(as_of=window.as_of, windows=(quality_window(window, names),))
    assert outcome.deployment is not None
    assert report.model_dump(mode="json") == {
        "version": "v1",
        "as_of": "2026-12-17T00:12:00Z",
        "windows": [
            {
                "start_time": "2026-12-17T00:00:00Z",
                "end_time": "2026-12-17T00:10:00Z",
                "complete": True,
                "attempts_complete": True,
                "successful_requests": 54,
                "failed_requests": 3,
                "excluded_requests": 67,
                "unknown_requests": 0,
                "unknown_attempts": 0,
                "excluded_by_reason": {"caller_budget": 66, "invalid_request": 1},
                "failures": [
                    {"stage": "routing", "channel": "", "model": _MODEL, "reason": "router_rate_limit", "count": 3}
                ],
                "attempts": [
                    {
                        "channel": channel,
                        "model": _MODEL,
                        "deployment": outcome.deployment.name,
                        "success": 54,
                        "failure": 1,
                        "excluded": 0,
                        "unknown": 0,
                        "by_reason": {"upstream_502": 1},
                    }
                ],
            }
        ],
    }
    assert target.identifier not in report.model_dump_json()


@pytest.mark.parametrize(
    ("unknown_requests", "unknown_attempts"),
    ((0, 32), (0, 29), (1, 0), (1, 32)),
)
def test_legacy_unknowns_count_as_failures_without_blocking_collection(
    unknown_requests: int, unknown_attempts: int
) -> None:
    request_outcomes: Final = ((_LEGACY_UNKNOWN, unknown_requests),) if unknown_requests else ()
    attempt: Final = Metric(unit="attempt", dimensions=dimensions(_MODEL, _TARGET), result=_LEGACY_UNKNOWN)
    rows: Final = {
        **_heartbeats(("first", "second", "third", "fourth")),
        **_results((SUCCESS, 54), (_ROUTING, 3), *request_outcomes),
        **({attempt.model_dump_json(): unknown_attempts} if unknown_attempts else {}),
    }
    snapshot: Final = summarize(_START, _NOW, rows, 4)
    requests: Final = request_window(snapshot, {})
    attempts: Final = attempt_window(snapshot, {})
    assert requests.complete and attempts.complete
    assert requests.total_requests == 57 + unknown_requests
    assert requests.successful_requests == 54 and requests.failed_requests == 3 + unknown_requests
    assert sum(row.count for row in requests.failures) == requests.failed_requests
    assert sum(group.failure for group in attempts.attempts) == attempts.total_attempts == unknown_attempts
    assert requests.error_rate_pct == (6.90 if unknown_requests else 5.26)
    assert "unknown" not in requests.model_dump_json() and "unknown" not in attempts.model_dump_json()


@pytest.mark.parametrize(
    ("now", "workers", "gap", "expected"),
    (
        (_NOW, 2, None, (True, True)),
        (_START + 1, 2, None, (False, False)),
        (_NOW - 1, 2, None, (False, False)),
        (_NOW, 3, None, (False, False)),
        (_NOW, 2, "gap", (False, False)),
        (_NOW, 2, "gap:request", (False, True)),
        (_NOW, 2, "gap:attempt", (True, False)),
    ),
)
def test_v1_collection_gaps_only_block_the_affected_metrics(
    now: int, workers: int, gap: str | None, expected: tuple[bool, bool]
) -> None:
    fields: Final = {**_heartbeats(("first", "second")), **({gap: 1} if gap else {})}
    snapshot: Final = quality_window(summarize(_START, now, fields, workers), {})
    assert (snapshot.complete, snapshot.attempts_complete) == expected


@pytest.mark.parametrize(("unit", "expected"), (("request", (True, False)), ("attempt", (False, True))))
def test_each_queue_must_drain_to_cover_its_own_intervals(unit: str, expected: tuple[bool, bool]) -> None:
    rolling: Final = {**_heartbeats(("old",)), **{f"hb:{unit}:{slot}:new": 1 for slot in range(WINDOW // HEARTBEAT)}}
    snapshot: Final = summarize(_START, _NOW, rolling, 2)
    assert (snapshot.complete, snapshot.attempts_complete) == expected


def test_v1_failure_groups_merge_deployments_and_redact_unsafe_registry_values() -> None:
    model, channel = "sk-not-for-display", "https://user:pass@invalid.test"
    rows: Final = {
        Metric(
            unit="request",
            dimensions=dimensions(model, Deployment(model, channel, identifier)),
            result=upstream(429, None),
        ).model_dump_json(): count
        for identifier, count in (("first", 3), ("second", 4))
    }
    names: Final = display_names(frozenset({model}), frozenset({channel}))
    snapshot: Final = quality_window(summarize(_START, _NOW, rows, 2), names)
    (group,) = snapshot.failures
    assert group.reason == "upstream_rate_limit"
    assert group.count == snapshot.failed_requests == 7
    assert group.stage == "upstream"
    assert group.model.startswith("model-") and group.channel.startswith("channel-")
    assert channel not in snapshot.model_dump_json() and model not in snapshot.model_dump_json()
    assert not snapshot.complete
