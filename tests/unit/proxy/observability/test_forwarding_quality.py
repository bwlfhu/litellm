from datetime import datetime
from typing import Final

import pytest

from litellm.litellm_core_utils.forwarding import Deployment
from litellm.proxy.observability.forwarding_quality import (
    CANCELLED,
    GRACE,
    HEARTBEAT,
    INTERRUPTED,
    INVALID,
    SUCCESS,
    UNKNOWN,
    WINDOW,
    Metric,
    Result,
    caller,
    dimensions,
    rejection,
    summarize,
    upstream,
)
from litellm.proxy.observability.forwarding_store import bucket
from litellm.types.router import RouterRateLimitError

_START: Final = int(datetime.fromisoformat("2026-12-17T08:00:00+08:00").timestamp())
_NOW: Final = _START + WINDOW + GRACE
_MODEL: Final = "test-model"
_TARGET: Final = Deployment(_MODEL, "test-channel", "test-deployment")
_BUDGET: Final = caller(422, "budget_exceeded")
_ROUTING: Final = rejection(RouterRateLimitError(_MODEL, 10.0, False, []), True)
_COOLDOWN: Final = rejection(
    RouterRateLimitError(_MODEL, 10.0, False, [_TARGET.identifier], model_ids=(_TARGET.identifier,)), True
)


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
    assert counts.total == counts.success + counts.failure + counts.excluded + counts.unknown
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
    revised: Final = summarize(_START, _NOW, {**covered, **_results((UNKNOWN, 1))}, 2)
    assert (revised.coverage, revised.complete, revised.requests.unknown) == ("unknown", False, 1)
    assert revised.requests.error_rate_pct is None
