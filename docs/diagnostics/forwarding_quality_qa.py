import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final

import httpx
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app: Final = FastAPI()
CASES: Final = (
    ("chat/completions", "chat", False, 200),
    ("responses", "responses", False, 200),
    ("messages", "messages", False, 200),
    ("chat/completions", "chat", True, 200),
    ("responses", "responses", True, 200),
    ("messages", "messages", True, 200),
    ("chat/completions", "broken", True, 200),
    ("chat/completions", "bad", False, 502),
    ("chat/completions", "a", False, 200),
    ("chat/completions", "denied", False, 401),
)


@app.post("/{path:path}")
async def upstream(path: str, request: Request):
    body: Final = await request.json()
    model: Final = body["model"]
    if model.startswith("fail"):
        return JSONResponse({"error": {"message": "scripted upstream"}}, status_code=int(model[4:]))
    chat: Final = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1,
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    response: Final = {
        "id": "resp_qa",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": model,
        "output": [],
        "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        "parallel_tool_calls": False,
        "tool_choice": "auto",
        "tools": [],
    }
    message: Final = {
        "id": "msg_qa",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    value: Final = response if path.endswith("responses") else message if path.endswith("messages") else chat
    if not body.get("stream"):
        return value

    async def stream():
        if value is chat:
            yield (
                "data: "
                + json.dumps(
                    {
                        **chat,
                        "object": "chat.completion.chunk",
                        "choices": [
                            {"index": 0, "delta": {"role": "assistant", "content": "ok"}, "finish_reason": None}
                        ],
                    }
                )
                + "\n\n"
            )
            if model == "broken":
                return
            yield (
                "data: "
                + json.dumps(
                    {
                        **chat,
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    }
                )
                + "\n\n"
            )
            yield "data: [DONE]\n\n"
        if value is response:
            yield (
                "event: response.completed\ndata: "
                + json.dumps(
                    {
                        "type": "response.completed",
                        "response": response,
                        "sequence_number": 1,
                    }
                )
                + "\n\n"
            )
        if value is message:
            yield "event: message_start\ndata: " + json.dumps({"type": "message_start", "message": message}) + "\n\n"
            yield 'event: message_stop\ndata: {"type":"message_stop"}\n\n'

    return StreamingResponse(stream(), media_type="text/event-stream")


def config(path: Path) -> None:
    base: Final = yaml.safe_load(Path("litellm/proxy/dev_config.yaml").read_text())
    models: Final = (
        ("chat", "openai/qa-chat"),
        ("responses", "openai/qa-responses"),
        ("messages", "anthropic/qa-messages"),
        ("broken", "openai/broken"),
        ("bad", "openai/fail502"),
        ("a", "openai/fail502"),
        ("denied", "openai/fail401"),
    )
    path.write_text(
        yaml.safe_dump(
            {
                **{key: value for key, value in base.items() if key != "sandbox_tools"},
                "model_list": [
                    {
                        "model_name": alias,
                        "litellm_params": {
                            "model": model,
                            "api_key": "scripted",
                            "api_base": "http://127.0.0.1:16488" + ("" if alias == "messages" else "/v1"),
                        },
                        "model_info": {"id": "qa-" + alias, "access_groups": ["line-" + alias]},
                    }
                    for alias, model in models
                ],
                "general_settings": {
                    "master_key": "os.environ/LITELLM_MASTER_KEY",
                    "coordination_redis": {"host": "127.0.0.1", "port": 16487},
                },
                "router_settings": {
                    "redis_host": "127.0.0.1",
                    "redis_port": 16487,
                    "num_retries": 0,
                    "fallbacks": [{"a": ["chat"]}],
                },
                "litellm_settings": {"drop_params": True},
            }
        )
    )


def probe(writer: str, reader: str) -> None:
    headers: Final = {"Authorization": f"Bearer {os.environ['LITELLM_MASTER_KEY']}"}
    now: Final = datetime.now(timezone.utc)
    start: Final = now.replace(minute=now.minute // 10 * 10, second=0, microsecond=0)
    params: Final = {
        "start_time": start.isoformat(),
        "end_time": (start + timedelta(minutes=20)).isoformat(),
        "interval": "10m",
    }
    with httpx.Client(base_url=writer, headers=headers, timeout=30) as client:
        for route, model, streamed, expected in CASES:
            payload = (
                {"input": "hello"}
                if route == "responses"
                else {
                    "messages": [{"role": "user", "content": "hello"}],
                    "max_tokens": 8,
                }
            )
            actual = client.post(f"/v1/{route}", json={**payload, "model": model, "stream": streamed})
            assert actual.status_code == expected, (route, model, actual.status_code)
            sys.stdout.write(f"{route} {model} {streamed} {actual.status_code}\n")
        invalid: Final = {"Authorization": "Bearer invalid"}
        rejected: Final = client.post("/v1/chat/completions", headers=invalid, json={"model": "chat", "messages": []})
        assert rejected.status_code == 401
    with httpx.Client(base_url=reader, headers=headers, timeout=30) as client:
        legacy: Final = client.get("/observability/routing-stats").raise_for_status().json()
        attempts: Final = [(row["model_id"], row["success"], row["failure"]) for row in legacy["items"]]
        sys.stdout.write(f"routing {attempts}\n")
        path: Final = "/observability/forwarding-quality"
        stats: Final = client.get(path, params=params)
        sys.stdout.write(f"quality {stats.status_code}\n")
        assert client.get(path, params=params, headers=invalid).status_code in (401, 403)
        assert client.get(path, params={**params, "interval": "1h"}).status_code == 422
        assert (
            client.get(path, params={**params, "start_time": start.replace(tzinfo=None).isoformat()}).status_code == 422
        )
        seven: Final = {
            "start_time": (start - timedelta(minutes=70)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "interval": "10m",
        }
        history: Final = client.get(path, params=seven).raise_for_status().json()
        assert history["version"] == "v1" and history["as_of"].endswith("Z")
        assert len(history["windows"]) == 7
        assert history["windows"][0]["start_time"] == seven["start_time"]
        assert history["windows"][-1]["end_time"] == seven["end_time"]
        windows: Final = stats.raise_for_status().json()["windows"]
        assert client.get(path, params=params).raise_for_status().json()["windows"] == windows
        requests: Final = client.get(f"{path}/requests", params=params).raise_for_status().json()
        attempts_report: Final = client.get(f"{path}/attempts", params=params).raise_for_status().json()
        assert requests["version"] == attempts_report["version"] == "v2"
        for route in ("requests", "attempts"):
            assert client.get(f"{path}/{route}", params=params, headers=invalid).status_code in (401, 403)
        for result, diagnostic in zip(requests["windows"], attempts_report["windows"], strict=True):
            assert "unknown_requests" not in result and "attempts" not in result
            assert "unknown_attempts" not in diagnostic and "successful_requests" not in diagnostic
            assert result["total_requests"] == (
                result["successful_requests"] + result["failed_requests"] + result["excluded_requests"]
            )
            assert diagnostic["total_attempts"] == sum(
                item["success"] + item["failure"] + item["excluded"] for item in diagnostic["attempts"]
            )
        assert sum(result["total_requests"] for result in requests["windows"]) == 11
        assert sum(item["total_attempts"] for item in attempts_report["windows"]) == 11
        for window in windows:
            if window["successful_requests"]:
                sys.stdout.write(json.dumps(window, indent=2) + "\n")
            assert sum(row["count"] for row in window["failures"]) == window["failed_requests"]
            assert sum(window["excluded_by_reason"].values()) == window["excluded_requests"]
            assert sum(row["unknown"] for row in window["attempts"]) == window["unknown_attempts"]
            assert not window["complete"] or window["unknown_requests"] == 0
            assert not window["attempts_complete"] or window["unknown_attempts"] == 0
        fields: Final = ("successful_requests", "failed_requests", "excluded_requests", "unknown_requests")
        totals: Final = tuple(sum(window[name] for window in windows) for name in fields)
        assert totals == (7, 3, 1, 0), totals
        rows: Final = tuple(row for window in windows for row in window["attempts"])
        assert tuple(sum(row[name] for row in rows) for name in ("success", "failure", "excluded")) == (7, 4, 0)
        assert sum(row["by_reason"].get("upstream_502", 0) for row in rows) == 2


async def store_probe() -> None:
    from litellm._uuid import uuid
    from litellm.caching.redis_cache import RedisCache
    from litellm.proxy.observability.forwarding_quality import GRACE, SUCCESS, UNATTRIBUTED, WINDOW, Metric, dimensions
    from litellm.proxy.observability.forwarding_store import Collector, Event, Store, bucket

    cache: Final = RedisCache(host="127.0.0.1", port=16487)
    backing: Final = Collector(cache, 2).store
    namespace: Final = f"{backing.namespace}:qa:{uuid.uuid4().hex}"
    writer: Final = Store(backing.client, namespace, 2)
    reader: Final = Store(backing.client, namespace, 2)
    now: Final = datetime.now(timezone.utc).timestamp()
    start: Final = bucket(now) - 2 * WINDOW
    seen: Final = Event(
        uuid.uuid4().hex, start + WINDOW - 1, Metric(unit="request", dimensions=dimensions(None, None), result=SUCCESS)
    )
    late: Final = Event(
        uuid.uuid4().hex,
        start + WINDOW - 1,
        Metric(unit="request", dimensions=dimensions(None, None), result=UNATTRIBUTED),
    )
    assert now > start + WINDOW + GRACE
    assert (await reader.read(start, now)).coverage == "missing"
    await asyncio.gather(writer.record(seen), reader.record(seen))
    first: Final = await reader.read(start, now)
    assert (first.requests.total, first.requests.success, first.coverage) == (1, 1, "partial")
    await writer.record(late)
    revised: Final = await reader.read(start, now)
    assert (revised.requests.total, revised.requests.success, revised.requests.failure) == (2, 1, 1)
    assert (await reader.read(start + WINDOW, now)).requests.total == 0
    sys.stdout.write("Redis duplicate=1 late_total=2 failure=1 missing_vs_partial=distinct\n")


if __name__ == "__main__":
    if sys.argv[1] == "config":
        config(Path(sys.argv[2]))
    elif sys.argv[1] == "store":
        asyncio.run(store_probe())
    else:
        probe(sys.argv[2], sys.argv[3])
