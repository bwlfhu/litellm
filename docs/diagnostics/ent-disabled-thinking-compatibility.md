# ENT disabled-thinking compatibility

The external ENT Anthropic endpoint intermittently rejects `thinking.type=disabled` with an effort enum error. Tests reproduced failures without an effort, with output_config.effort=low, and with both output_config.effort=low and reasoning_effort=low. Preserving disabled thinking did not pass final image acceptance

The native HTTP handler now replaces disabled thinking with adaptive thinking for the ENT deepseek-flash backend only. It sets the effort to low when no valid explicit effort is present. Valid explicit effort is retained. The normalization runs after provider transformation so that the effective wire request is deterministic. Enabled and adaptive requests, other hosts, and other models are untouched

This prioritizes availability over turning thinking fully off and can consume reasoning tokens. The user authorized continuing with this tradeoff after the failed candidates were reported. It does not guarantee that an external provider will never fail or that oversized contexts will fit
