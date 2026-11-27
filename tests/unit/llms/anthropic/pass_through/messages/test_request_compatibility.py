from copy import deepcopy
from typing import Final

import pytest

from litellm.llms.anthropic.pass_through.messages.request_compatibility import normalize_ent_disabled_thinking_effort

_BASE: Final = "https://ent.mmkg.cloud"


def test_disabled_request_uses_adaptive_effort_without_changing_content():
    request = {
        "model": "deepseek-flash",
        "thinking": {"type": "disabled"},
        "max_tokens": 8000,
        "messages": [{"role": "user", "content": "diagnostic"}],
        "output_config": {"format": {"type": "json_schema", "schema": {"type": "object"}}},
    }
    original = deepcopy(request)
    result = normalize_ent_disabled_thinking_effort(request, _BASE)
    assert result["output_config"] == {**request["output_config"], "effort": "low"}
    assert result["reasoning_effort"] == "low"
    assert result["thinking"] == {"type": "adaptive"}
    assert result["messages"] is request["messages"]
    assert result["max_tokens"] == request["max_tokens"]
    assert request == original


@pytest.mark.parametrize(
    "base,overrides",
    [
        (_BASE, {"thinking": {"type": "adaptive"}}),
        (_BASE, {"thinking": {"type": "enabled", "budget_tokens": 2000}}),
        (_BASE, {"thinking": None}),
        (_BASE, {"model": "other-model"}),
        ("https://other.example", {}),
        ("https://ent.mmkg.cloud.attacker.test", {}),
        (None, {}),
    ],
)
def test_explicit_effort_and_unrelated_requests_are_untouched(base, overrides):
    request = {"model": "deepseek-flash", "thinking": {"type": "disabled"}, **overrides}
    assert normalize_ent_disabled_thinking_effort(request, base) is request


def test_disabled_request_keeps_explicit_effort_when_enabling_compatibility_thinking():
    request = {"model": "deepseek-flash", "thinking": {"type": "disabled"}, "output_config": {"effort": "high"}}
    result = normalize_ent_disabled_thinking_effort(request, _BASE)
    assert result["thinking"] == {"type": "adaptive"}
    assert result["output_config"] == {"effort": "high"}
    assert result["reasoning_effort"] == "high"
