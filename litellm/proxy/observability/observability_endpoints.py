"""Read-only control-plane observability endpoints."""

import asyncio
import math
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Annotated, Final, Literal, TypeAlias

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, status
from pydantic import AwareDatetime, BaseModel, TypeAdapter, ValidationError

from litellm.proxy._types import UserAPIKeyAuth, user_api_key_has_admin_view
from litellm.proxy.auth.user_api_key_auth import user_api_key_auth
from litellm.proxy.observability.forwarding_quality import (
    WINDOW,
    AttemptReport,
    Label,
    Report,
    RequestReport,
    Window,
    attempt_window,
    display_names,
    quality_window,
    request_window,
)
from litellm.proxy.observability.forwarding_store import Collector
from litellm.proxy.observability.routing_stats import RoutingStatsStore

router: Final = APIRouter()


_Snapshot: TypeAlias = tuple[datetime, tuple[Window, ...], Mapping[Label, str]]


async def _forwarding_snapshot(
    request: Request,
    user_api_key_dict: Annotated[UserAPIKeyAuth, Depends(user_api_key_auth)],
    start_time: Annotated[AwareDatetime, Query(description="Inclusive RFC 3339 start aligned to ten minutes")],
    end_time: Annotated[AwareDatetime, Query(description="Exclusive RFC 3339 end at most one day after start")],
    interval: Literal["10m"] = Query(default="10m"),
) -> _Snapshot:
    if not user_api_key_has_admin_view(user_api_key_dict):
        raise HTTPException(status_code=403, detail="Admin view permission required")
    first, stop = start_time.timestamp(), end_time.timestamp()
    if first % WINDOW or stop % WINDOW or not 0 < stop - first <= 86400:
        raise HTTPException(status_code=422, detail="Expected aligned ten-minute windows spanning at most one day")
    application: Final[object] = request.scope.get("app")
    collector: Final[object] = (
        getattr(application.state, "forwarding", None) if isinstance(application, FastAPI) else None
    )
    if not isinstance(collector, Collector):
        raise HTTPException(status_code=503, detail="Forwarding quality collection is unavailable")
    from litellm.proxy.proxy_server import llm_router

    now: Final = datetime.now(timezone.utc)
    try:
        windows: Final = await asyncio.gather(
            *(collector.store.read(timestamp, now.timestamp()) for timestamp in range(int(first), int(stop), WINDOW))
        )
        deployments: Final = _deployments(llm_router)
        models: Final = frozenset(name for entry in deployments if isinstance(name := entry.get("model_name"), str))
        channels: Final = frozenset(channel for entry in deployments if (channel := _channel(entry)))
        names: Final = display_names(models, channels)
        return now, tuple(windows), names
    except Exception as error:
        raise HTTPException(status_code=503, detail="Forwarding quality read failed") from error


@router.get("/observability/forwarding-quality/requests", tags=["observability"])
async def get_forwarding_requests(snapshot: Annotated[_Snapshot, Depends(_forwarding_snapshot)]) -> RequestReport:
    """Return one final outcome per external request, independently of deployment attempts."""
    now, windows, names = snapshot
    return RequestReport(as_of=now, windows=tuple(request_window(window, names) for window in windows))


@router.get("/observability/forwarding-quality/attempts", tags=["observability"])
async def get_forwarding_attempts(snapshot: Annotated[_Snapshot, Depends(_forwarding_snapshot)]) -> AttemptReport:
    """Return deployment attempts, including retries and fallbacks."""
    now, windows, names = snapshot
    return AttemptReport(as_of=now, windows=tuple(attempt_window(window, names) for window in windows))


@router.get("/observability/forwarding-quality", tags=["observability"], deprecated=True)
async def get_forwarding_quality(snapshot: Annotated[_Snapshot, Depends(_forwarding_snapshot)]) -> Report:
    """Read the combined v1 compatibility snapshot. Retired unknown counters are always zero."""
    now, windows, names = snapshot
    return Report(as_of=now, windows=tuple(quality_window(window, names) for window in windows))


class RoutingStatsItem(BaseModel, frozen=True):
    model_id: str
    model_group: str
    channel: str
    api_base: str
    requests: int
    upstream_attempts: int
    success: int
    failure: int
    upstream_failure: int
    active_requests: int
    latency_p50_ms: int | None
    latency_p95_ms: int | None
    latency_avg_ms: float | None
    latency_max_ms: int | None
    latency_overflow_count: int
    last_seen: str


class RoutingStatsResponse(BaseModel, frozen=True):
    window: Literal["1m", "5m", "15m"]
    as_of: str
    items: tuple[RoutingStatsItem, ...]


class CooldownStatus(BaseModel, frozen=True):
    status_code: int | None
    message: str | None
    started_at: str | None
    until: str | None
    remaining_seconds: float


class HealthStatus(BaseModel, frozen=True):
    reason: str | None
    checked_at: str | None


class ModelStatusItem(BaseModel, frozen=True):
    model_group: str
    deployment_id: str
    states: tuple[Literal["cooldown", "health_unhealthy"], ...]
    cooldown: CooldownStatus | None
    health: HealthStatus | None


class ModelStatusResponse(BaseModel, frozen=True):
    source: Literal["redis"]
    as_of: str
    router_deployments: int
    returned: int
    items: tuple[ModelStatusItem, ...]


_ROUTING_STATS_ITEMS: Final = TypeAdapter(tuple[RoutingStatsItem, ...])
_MAPPING_ADAPTER: Final = TypeAdapter(Mapping[str, object])
_OBJECTS_ADAPTER: Final = TypeAdapter(tuple[object, ...])
_EMPTY_MAPPING: Final[Mapping[str, object]] = MappingProxyType({})


def _as_mapping(value: object) -> Mapping[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    try:
        return _MAPPING_ADAPTER.validate_python(value)
    except ValidationError:
        return None


def _as_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            parsed: Final = float(value)
            return parsed if math.isfinite(parsed) else None
        except ValueError:
            return None
    return None


def _as_int(value: object) -> int | None:
    parsed: Final = _as_float(value)
    return None if parsed is None else int(parsed)


def _format_timestamp(value: object) -> str | None:
    timestamp: Final = _as_float(value)
    if timestamp is None:
        return None
    try:
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def _deployment_identity(deployment: Mapping[str, object], model: str | None) -> tuple[str, str] | None:
    model_info_raw: Final = deployment.get("model_info")
    model_info: Final = _as_mapping(model_info_raw) or _EMPTY_MAPPING
    deployment_id_raw: Final = model_info.get("id")
    model_group_raw: Final = deployment.get("model_name")
    deployment_id: Final = str(deployment_id_raw) if deployment_id_raw is not None else ""
    model_group: Final = str(model_group_raw) if model_group_raw is not None else ""
    team_public_model_name: Final = model_info.get("team_public_model_name")
    names: Final = frozenset(
        name
        for name in (
            deployment_id,
            model_group,
            team_public_model_name if isinstance(team_public_model_name, str) else None,
        )
        if isinstance(name, str) and name
    )
    if not deployment_id or not model_group:
        return None
    if model is not None and model not in names:
        return None
    return deployment_id, model_group


def _channel(entry: Mapping[str, object]) -> str | None:
    info: Final = _as_mapping(entry.get("model_info")) or _EMPTY_MAPPING
    groups: Final = info.get("access_groups")
    if isinstance(groups, (list, tuple)) and groups and isinstance(groups[0], str):
        return groups[0]
    return None


def _deployments(llm_router: object) -> tuple[Mapping[str, object], ...]:
    get_model_list: Final = getattr(llm_router, "get_model_list", None)
    if not callable(get_model_list):
        return ()
    raw_deployments: Final = get_model_list()
    if not isinstance(raw_deployments, list):
        return ()
    deployments: Final = _OBJECTS_ADAPTER.validate_python(raw_deployments)
    return tuple(filter(None, map(_as_mapping, deployments)))


def _get_status_deployments(llm_router: object, model: str | None) -> tuple[tuple[str, str], ...]:
    mappings: Final = _deployments(llm_router)
    identities: Final = tuple(filter(None, (_deployment_identity(deployment=entry, model=model) for entry in mappings)))
    return tuple(dict.fromkeys(identities))


def _build_cooldown_status(value: object, now: float) -> CooldownStatus | None:
    cooldown_value: Final = _as_mapping(value)
    if cooldown_value is None:
        return None
    timestamp: Final = _as_float(cooldown_value.get("timestamp"))
    cooldown_time: Final = _as_float(cooldown_value.get("cooldown_time"))
    if timestamp is None or cooldown_time is None:
        return None
    remaining_seconds: Final = timestamp + cooldown_time - now
    if remaining_seconds <= 0:
        return None
    message: Final = cooldown_value.get("exception_received")
    return CooldownStatus(
        status_code=_as_int(cooldown_value.get("status_code")),
        message=message if isinstance(message, str) else None,
        started_at=_format_timestamp(timestamp),
        until=_format_timestamp(timestamp + cooldown_time),
        remaining_seconds=round(remaining_seconds, 3),
    )


def _build_health_status(
    value: object,
    now: float,
    staleness_threshold: float,
) -> HealthStatus | None:
    health_value: Final = _as_mapping(value)
    if health_value is None or health_value.get("is_healthy") is not False:
        return None
    timestamp: Final = _as_float(health_value.get("timestamp"))
    if timestamp is None or now - timestamp >= staleness_threshold:
        return None
    reason: Final = health_value.get("reason")
    return HealthStatus(
        reason=reason if isinstance(reason, str) else None,
        checked_at=_format_timestamp(timestamp),
    )


def _build_model_status_item(
    deployment_id: str,
    model_group: str,
    cooldown_value: object,
    health_value: object,
    now: float,
    staleness_threshold: float,
) -> ModelStatusItem | None:
    cooldown: Final = _build_cooldown_status(value=cooldown_value, now=now)
    health: Final = _build_health_status(
        value=health_value,
        now=now,
        staleness_threshold=staleness_threshold,
    )
    if cooldown is None and health is None:
        return None
    states: Final[tuple[Literal["cooldown", "health_unhealthy"], ...]] = (
        *(("cooldown",) if cooldown is not None else ()),
        *(("health_unhealthy",) if health is not None else ()),
    )
    return ModelStatusItem(
        model_group=model_group,
        deployment_id=deployment_id,
        states=states,
        cooldown=cooldown,
        health=health,
    )


@router.get(
    "/observability/routing-stats",
    tags=["observability"],
)
async def get_routing_stats(
    user_api_key_dict: Annotated[UserAPIKeyAuth, Depends(user_api_key_auth)],
    window: Literal["1m", "5m", "15m"] = Query(default="5m"),
    channel: str | None = Query(default=None),
    model_group: str | None = Query(default=None),
) -> RoutingStatsResponse:
    """Return current deployment routing aggregates from coordination Redis."""
    if not user_api_key_has_admin_view(user_api_key_dict):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin view permission required")

    from litellm.proxy.proxy_server import redis_usage_cache

    if redis_usage_cache is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Routing statistics require a configured coordination Redis instance",
        )

    window_minutes: Final = int(window.removesuffix("m"))
    items: Final = await RoutingStatsStore(redis_cache=redis_usage_cache).query(
        window_minutes=window_minutes,
        channel=channel,
        model_group=model_group,
    )
    return RoutingStatsResponse(
        window=window,
        as_of=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        items=_ROUTING_STATS_ITEMS.validate_python(items),
    )


@router.get(
    "/observability/model-status",
    tags=["observability"],
)
async def get_model_status(
    user_api_key_dict: Annotated[UserAPIKeyAuth, Depends(user_api_key_auth)],
    model: str | None = Query(default=None, min_length=1),
) -> ModelStatusResponse:
    """Return active model exceptions stored in the Router's Redis cache."""
    if not user_api_key_has_admin_view(user_api_key_dict):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin view permission required")

    from litellm.proxy.proxy_server import llm_router

    if llm_router is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Model status requires an initialized LiteLLM Router",
        )

    router_health: Final = llm_router.health()
    cooldown_cache: Final = router_health.cooldowns
    cooldown_store: Final = cooldown_cache.cooldown_store
    health_checks: Final = router_health.health_checks
    if not cooldown_store.has_redis or not health_checks.store.has_redis:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Model status requires a configured Router Redis instance",
        )

    deployments: Final = _get_status_deployments(llm_router=llm_router, model=model)
    if not deployments:
        return ModelStatusResponse(
            source="redis",
            as_of=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            router_deployments=0,
            returned=0,
            items=(),
        )
    try:
        cooldown_values: Final = MappingProxyType(
            dict(
                await cooldown_cache.async_get_active_cooldowns(
                    model_ids=tuple(deployment_id for deployment_id, _ in deployments),
                    parent_otel_span=None,
                )
            )
        )
        health_values: Final = await health_checks.store.get() or _EMPTY_MAPPING
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to read model status from Redis",
        ) from exc

    now: Final = time.time()
    staleness_threshold: Final = _as_float(health_checks.staleness_threshold) or 0.0
    items: Final = tuple(
        filter(
            None,
            (
                _build_model_status_item(
                    deployment_id=deployment_id,
                    model_group=model_group,
                    cooldown_value=cooldown_values.get(deployment_id),
                    health_value=health_values.get(deployment_id),
                    now=now,
                    staleness_threshold=staleness_threshold,
                )
                for deployment_id, model_group in deployments
            ),
        )
    )
    return ModelStatusResponse(
        source="redis",
        as_of=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        router_deployments=len(deployments),
        returned=len(items),
        items=items,
    )
