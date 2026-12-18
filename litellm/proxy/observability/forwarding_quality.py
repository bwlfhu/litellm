import hashlib
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from itertools import chain, groupby
from types import MappingProxyType
from typing import Final, Literal, TypeAlias

from pydantic import BaseModel, Field, NonNegativeInt

from litellm import exceptions
from litellm.litellm_core_utils.forwarding import Deployment
from litellm.proxy.common_utils.proxy_rate_limit_error import PER_MODEL_RATE_LIMIT_DESCRIPTOR_KEYS, ProxyRateLimitError
from litellm.types.router import RouterRateLimitError, RouterRateLimitErrorBasic

WINDOW: Final = 600
GRACE: Final = 120
RETENTION: Final = 7 * 86400
HEARTBEAT: Final = 30
_CALLER_LIMITS: Final = PER_MODEL_RATE_LIMIT_DESCRIPTOR_KEYS | frozenset(
    (
        "api_key",
        "key",
        "team",
        "user",
        "end_user",
        "organization",
        "project",
        "customer_org",
        "customer_team",
        "customer_member",
    )
)
Unit: TypeAlias = Literal["request", "attempt"]
Kind: TypeAlias = Literal["success", "failure", "excluded", "unknown"]
Stage: TypeAlias = Literal[
    "auth", "input", "gateway", "router", "upstream", "transport", "stream", "client", "cache", "unknown"
]
Reason: TypeAlias = Literal[
    "completed",
    "authentication",
    "permission",
    "budget",
    "caller_limit",
    "invalid_input",
    "context_length",
    "content_policy",
    "cancelled",
    "cache_hit",
    "capacity",
    "gateway_error",
    "conversion",
    "cooldown",
    "router_limit",
    "no_deployment",
    "credentials",
    "balance",
    "upstream_limit",
    "upstream_http",
    "network",
    "timeout",
    "interrupted",
    "unattributed",
]


class Result(BaseModel, frozen=True):
    kind: Kind
    stage: Stage
    reason: Reason
    status: int | None = None


SUCCESS: Final = Result(kind="success", stage="upstream", reason="completed")
UNATTRIBUTED: Final = Result(kind="failure", stage="gateway", reason="unattributed")
INTERRUPTED: Final = Result(kind="failure", stage="stream", reason="interrupted")
CANCELLED: Final = Result(kind="excluded", stage="client", reason="cancelled")
CAPACITY: Final = Result(kind="failure", stage="gateway", reason="capacity")
INVALID: Final = Result(kind="excluded", stage="input", reason="invalid_input")


def upstream(status: int | None, error: Exception | None) -> Result:
    if isinstance(error, exceptions.ContextWindowExceededError):
        return Result(kind="excluded", stage="input", reason="context_length", status=status)
    if isinstance(error, exceptions.ContentPolicyViolationError):
        return Result(kind="excluded", stage="input", reason="content_policy", status=status)
    if isinstance(error, (exceptions.CallerCredentialRateLimitError, exceptions.CallerCredentialAuthenticationError)):
        return caller(429 if isinstance(error, exceptions.CallerCredentialRateLimitError) else 401)
    if isinstance(error, (TimeoutError, exceptions.Timeout)) or status == 408:
        return Result(kind="failure", stage="transport", reason="timeout", status=status)
    if status is None or isinstance(error, exceptions.APIConnectionError):
        return Result(kind="failure", stage="transport", reason="network", status=status)
    if isinstance(error, exceptions.PaymentRequiredError) or status == 402:
        return Result(kind="failure", stage="upstream", reason="balance", status=status)
    if status in (401, 403):
        return Result(kind="failure", stage="upstream", reason="credentials", status=status)
    if status == 429:
        return Result(kind="failure", stage="upstream", reason="upstream_limit", status=status)
    if status >= 500:
        return Result(kind="failure", stage="upstream", reason="upstream_http", status=status)
    if isinstance(error, exceptions.APIResponseValidationError):
        return Result(kind="failure", stage="gateway", reason="conversion", status=status)
    if 200 <= status < 300 and error is None:
        return SUCCESS
    return Result(kind="failure", stage="upstream", reason="unattributed", status=status)


def caller(status: int, category: str = "") -> Result:
    if category == "budget_exceeded":
        return Result(kind="excluded", stage="auth", reason="budget")
    if status == 429:
        return Result(kind="excluded", stage="auth", reason="caller_limit")
    if status in (401, 403) or category.endswith("_model_access_denied"):
        return Result(kind="excluded", stage="auth", reason="permission" if status == 403 else "authentication")
    if status in (400, 413, 422):
        return INVALID
    if status >= 500:
        return Result(kind="failure", stage="gateway", reason="gateway_error")
    return UNATTRIBUTED


def rejection(error: Exception, routed: bool) -> Result:
    if isinstance(error, RouterRateLimitError):
        return Result(
            kind="failure", stage="router", reason="cooldown" if error.all_deployments_in_cooldown else "router_limit"
        )
    if isinstance(error, RouterRateLimitErrorBasic):
        return Result(kind="failure", stage="router", reason="no_deployment")
    if isinstance(error, exceptions.BudgetExceededError) and not routed:
        return caller(422, "budget_exceeded")
    if isinstance(
        error,
        (
            exceptions.ContextWindowExceededError,
            exceptions.ContentPolicyViolationError,
            exceptions.Timeout,
            TimeoutError,
        ),
    ):
        return upstream(None, error)
    if not routed and isinstance(error, (exceptions.BadRequestError, exceptions.InvalidRequestError)):
        return INVALID
    if isinstance(error, ProxyRateLimitError):
        return caller(429) if error.descriptor_key in _CALLER_LIMITS else CAPACITY
    if isinstance(error, exceptions.CallerCredentialRateLimitError):
        return caller(429)
    if isinstance(error, (exceptions.ServiceUnavailableError, exceptions.InternalServerError)):
        return Result(kind="failure", stage="gateway", reason="gateway_error")
    return UNATTRIBUTED


class Label(BaseModel, frozen=True):
    id: str = Field(pattern=r"^[0-9a-f]{24}$")
    name: str = Field(pattern=r"^(model|channel|deployment)-[0-9a-f]{10}$")


def label(prefix: str, value: str | None) -> Label | None:
    if not value:
        return None
    digest: Final = hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:24]
    return Label(id=digest, name=f"{prefix}-{digest[:10]}")


class Dimensions(BaseModel, frozen=True):
    model: Label | None
    channel: Label | None
    deployment: Label | None


def dimensions(model: str | None, target: Deployment | None) -> Dimensions:
    return Dimensions(
        model=label("model", model),
        channel=label("channel", target.channel if target else None),
        deployment=label("deployment", target.identifier if target else None),
    )


class Metric(BaseModel, frozen=True):
    unit: Unit
    dimensions: Dimensions
    result: Result


class Breakdown(BaseModel, frozen=True):
    result: Result
    count: int


class Counts(BaseModel, frozen=True):
    total: int
    success: int
    failure: int
    excluded: int
    valid: int
    error_rate_pct: float | None
    breakdown: tuple[Breakdown, ...]


class Group(BaseModel, frozen=True):
    dimensions: Dimensions
    counts: Counts


Coverage: TypeAlias = Literal["open", "settling", "missing", "partial", "complete"]


class Window(BaseModel, frozen=True):
    start: datetime
    end: datetime
    as_of: datetime
    complete_after: datetime
    version: Literal["forwarding.v1"] = "forwarding.v1"
    coverage: Coverage
    complete: bool
    attempts_complete: bool
    covered_intervals: int
    expected_intervals: int
    expected_workers: int
    requests: Counts
    attempts: Counts
    request_groups: tuple[Group, ...]
    attempt_groups: tuple[Group, ...]


FailureStage: TypeAlias = Literal["routing", "gateway", "upstream", "transport"]


class Failure(BaseModel, frozen=True):
    stage: FailureStage
    channel: str
    model: str
    reason: str
    count: NonNegativeInt


class AttemptGroup(BaseModel, frozen=True):
    channel: str
    model: str
    deployment: str
    success: NonNegativeInt
    failure: NonNegativeInt
    excluded: NonNegativeInt
    by_reason: Mapping[str, NonNegativeInt]


class RequestWindow(BaseModel, frozen=True):
    start_time: datetime
    end_time: datetime
    complete: bool
    total_requests: NonNegativeInt
    successful_requests: NonNegativeInt
    failed_requests: NonNegativeInt
    excluded_requests: NonNegativeInt
    error_rate_pct: float | None
    excluded_by_reason: Mapping[str, NonNegativeInt]
    failures: tuple[Failure, ...]


class AttemptWindow(BaseModel, frozen=True):
    start_time: datetime
    end_time: datetime
    complete: bool
    total_attempts: NonNegativeInt
    attempts: tuple[AttemptGroup, ...]


class RequestReport(BaseModel, frozen=True):
    version: Literal["v2"] = "v2"
    as_of: datetime
    windows: tuple[RequestWindow, ...]


class AttemptReport(BaseModel, frozen=True):
    version: Literal["v2"] = "v2"
    as_of: datetime
    windows: tuple[AttemptWindow, ...]


class Attempts(AttemptGroup, frozen=True):
    unknown: Literal[0] = 0


class QualityWindow(BaseModel, frozen=True):
    start_time: datetime
    end_time: datetime
    complete: bool
    attempts_complete: bool
    successful_requests: NonNegativeInt
    failed_requests: NonNegativeInt
    excluded_requests: NonNegativeInt
    unknown_requests: Literal[0] = 0
    unknown_attempts: Literal[0] = 0
    excluded_by_reason: Mapping[str, NonNegativeInt]
    failures: tuple[Failure, ...]
    attempts: tuple[Attempts, ...]


class Report(BaseModel, frozen=True):
    version: Literal["v1"] = "v1"
    as_of: datetime
    windows: tuple[QualityWindow, ...]


_REASONS: Final = MappingProxyType(
    {
        "authentication": "caller_auth",
        "permission": "caller_permission",
        "budget": "caller_budget",
        "caller_limit": "caller_rate_limit",
        "invalid_input": "invalid_request",
        "cancelled": "caller_cancelled",
        "capacity": "gateway_capacity",
        "conversion": "gateway_conversion",
        "cooldown": "no_available_deployment",
        "no_deployment": "no_available_deployment",
        "router_limit": "router_rate_limit",
        "credentials": "upstream_auth",
        "balance": "upstream_budget",
        "upstream_limit": "upstream_rate_limit",
        "network": "connection",
        "interrupted": "stream_interrupted",
    }
)


def _reason(result: Result) -> str:
    if result.reason == "upstream_http" and result.status is not None:
        return f"upstream_{result.status}"
    return _REASONS.get(result.reason, result.reason)


def _stage(stage: Stage) -> FailureStage:
    if stage == "router":
        return "routing"
    if stage in ("stream", "transport"):
        return "transport"
    return "upstream" if stage == "upstream" else "gateway"


def _reasons(counts: Counts, kind: Kind) -> Mapping[str, int]:
    rows: Final = tuple(item for item in counts.breakdown if item.result.kind == kind)
    return {
        reason: sum(item.count for item in rows if _reason(item.result) == reason)
        for reason in sorted({_reason(item.result) for item in rows})
    }


def display_names(models: frozenset[str], channels: frozenset[str]) -> Mapping[Label, str]:
    return {
        **{
            key: name
            for name in models
            if (
                re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}", name)
                and not name.lower().startswith(("sk-", "key-", "token-", "bearer-"))
                and (key := label("model", name))
            )
        },
        **{
            channel_key: name
            for name in channels
            if (
                re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,23}", name)
                and not name.lower().startswith(("sk-", "key-", "token-", "bearer-"))
                and (channel_key := label("channel", name))
            )
        },
    }


def request_window(window: Window, names: Mapping[Label, str]) -> RequestWindow:
    def display(value: Label | None) -> str:
        return names.get(value, value.name) if value else ""

    def failures(group: Group) -> tuple[tuple[tuple[FailureStage, str, str, str], int], ...]:
        channel, model = display(group.dimensions.channel), display(group.dimensions.model)
        return tuple(
            ((_stage(item.result.stage), channel, model, _reason(item.result)), item.count)
            for item in group.counts.breakdown
            if item.result.kind == "failure"
        )

    ordered: Final = sorted(chain.from_iterable(map(failures, window.request_groups)))
    return RequestWindow(
        start_time=window.start,
        end_time=window.end,
        complete=window.complete,
        total_requests=window.requests.total,
        successful_requests=window.requests.success,
        failed_requests=window.requests.failure,
        excluded_requests=window.requests.excluded,
        error_rate_pct=window.requests.error_rate_pct,
        excluded_by_reason=_reasons(window.requests, "excluded"),
        failures=tuple(
            Failure(stage=stage, channel=channel, model=model, reason=reason, count=sum(row[1] for row in rows))
            for (stage, channel, model, reason), rows in groupby(ordered, key=lambda row: row[0])
        ),
    )


def attempt_window(window: Window, names: Mapping[Label, str]) -> AttemptWindow:
    def display(value: Label | None) -> str:
        return names.get(value, value.name) if value else ""

    return AttemptWindow(
        start_time=window.start,
        end_time=window.end,
        complete=window.attempts_complete,
        total_attempts=window.attempts.total,
        attempts=tuple(
            AttemptGroup(
                channel=display(group.dimensions.channel),
                model=display(group.dimensions.model),
                deployment=display(group.dimensions.deployment),
                success=group.counts.success,
                failure=group.counts.failure,
                excluded=group.counts.excluded,
                by_reason=_reasons(group.counts, "failure"),
            )
            for group in window.attempt_groups
        ),
    )


def quality_window(window: Window, names: Mapping[Label, str]) -> QualityWindow:
    requests: Final = request_window(window, names)
    attempts: Final = attempt_window(window, names)
    return QualityWindow(
        start_time=requests.start_time,
        end_time=requests.end_time,
        complete=requests.complete,
        attempts_complete=attempts.complete,
        successful_requests=requests.successful_requests,
        failed_requests=requests.failed_requests,
        excluded_requests=requests.excluded_requests,
        excluded_by_reason=requests.excluded_by_reason,
        failures=requests.failures,
        attempts=tuple(Attempts.model_validate(row, from_attributes=True) for row in attempts.attempts),
    )


def _settled(result: Result) -> Result:
    if result.kind == "unknown":
        return result.model_copy(update={"kind": "failure"})
    if result.reason == "cache_hit":
        return SUCCESS
    return result


def _counts(rows: Mapping[Metric, int]) -> Counts:
    outcomes: Final = tuple((_settled(metric.result), value) for metric, value in rows.items())

    def count(kind: Kind) -> int:
        return sum(number for result, number in outcomes if result.kind == kind)

    success, failure = count("success"), count("failure")
    valid: Final = success + failure
    results: Final = frozenset(result for result, _ in outcomes)
    return Counts(
        total=sum(rows.values()),
        success=success,
        failure=failure,
        excluded=count("excluded"),
        valid=valid,
        error_rate_pct=round(100 * failure / valid, 2) if valid else None,
        breakdown=tuple(
            Breakdown(result=result, count=sum(number for outcome, number in outcomes if outcome == result))
            for result in sorted(results, key=Result.model_dump_json)
            if result.kind != "success"
        ),
    )


def _groups(rows: Mapping[Metric, int]) -> tuple[Group, ...]:
    ordered: Final = sorted(rows, key=lambda metric: metric.dimensions.model_dump_json())
    return tuple(
        Group(dimensions=key, counts=_counts({metric: rows[metric] for metric in metrics}))
        for key, metrics in groupby(ordered, key=lambda metric: metric.dimensions)
    )


def _utc(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def summarize(start: int, now: float, fields: Mapping[str, int], workers: int) -> Window:
    rows: Final = {Metric.model_validate_json(key): value for key, value in fields.items() if key.startswith("{")}
    requests: Final = {key: value for key, value in rows.items() if key.unit == "request"}
    attempts: Final = {key: value for key, value in rows.items() if key.unit == "attempt"}
    intervals: Final = WINDOW // HEARTBEAT
    end: Final = start + WINDOW
    totals, attempts_total = _counts(requests), _counts(attempts)

    def covered(unit: Unit) -> int:
        def enough_workers(slot: int) -> bool:
            prefixes: Final = (f"hb:{slot}:", f"hb:{unit}:{slot}:")
            return sum(key.startswith(prefixes) for key in fields) >= workers

        return sum(map(enough_workers, range(intervals)))

    def coverage(unit: Unit, slots: int) -> Coverage:
        if now < end:
            return "open"
        if not fields:
            return "missing"
        if now < end + GRACE:
            return "settling"
        if slots < intervals or "gap" in fields or f"gap:{unit}" in fields:
            return "partial"
        return "complete"

    request_slots: Final = covered("request")
    request_coverage: Final = coverage("request", request_slots)
    return Window(
        start=_utc(start),
        end=_utc(end),
        as_of=_utc(now),
        complete_after=_utc(end + GRACE),
        coverage=request_coverage,
        complete=request_coverage == "complete",
        attempts_complete=coverage("attempt", covered("attempt")) == "complete",
        covered_intervals=request_slots,
        expected_intervals=intervals,
        expected_workers=workers,
        requests=totals,
        attempts=attempts_total,
        request_groups=_groups(requests),
        attempt_groups=_groups(attempts),
    )
