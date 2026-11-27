from collections.abc import Mapping
from typing import Final
from urllib.parse import urlsplit

_ENT_HOST: Final = "ent.mmkg.cloud"
_ENT_MODELS: Final = frozenset(("deepseek-flash",))


def normalize_ent_disabled_thinking_effort(request_body: dict[str, object], api_base: str | None) -> dict[str, object]:
    model: Final = request_body.get("model")
    thinking: Final = request_body.get("thinking")
    output_config: Final = request_body.get("output_config")
    if (
        api_base is None
        or urlsplit(api_base).hostname != _ENT_HOST
        or not isinstance(model, str)
        or model.removeprefix("anthropic/") not in _ENT_MODELS
        or not isinstance(thinking, Mapping)
        or thinking.get("type") != "disabled"
        or (output_config is not None and not isinstance(output_config, Mapping))
    ):
        return request_body
    existing_output: Final[Mapping[str, object]] = output_config if isinstance(output_config, Mapping) else {}
    existing_effort: Final = existing_output.get("effort") or request_body.get("reasoning_effort")
    effort: Final = existing_effort if existing_effort in ("low", "medium", "high", "xhigh", "max") else "low"
    return {
        **request_body,
        "thinking": {"type": "adaptive"},
        "output_config": {**existing_output, "effort": effort},
        "reasoning_effort": effort,
    }
