# Disabled thinking on the ENT Anthropic endpoint

ENT can return an effort enum error for an Anthropic Messages request carrying `thinking.type=disabled` without an effort. Replacing the value with `off` is not a compatible remedy. Direct API probes also showed that setting only `output_config.effort=low` can still fail intermittently

For the ENT `deepseek-flash` backend, the native HTTP request handler now supplies both `reasoning_effort=low` and `output_config.effort=low` when the final provider request explicitly disables thinking and has no output effort. This happens after the Anthropic transformation so that the transformation cannot reinterpret the default effort as a request to enable legacy thinking. Explicit output effort, enabled or adaptive thinking, other hosts and other models keep their existing requests

Validation covered 12 live requests pinned to three deployment IDs, using both JSON and complete SSE responses. All completed. Each of the six JSON responses reported zero reasoning tokens. The focused compatibility and native HTTP handler tests passed 49 cases. A prior candidate that supplied only output_config failed one of six live deployment checks and was not deployed

This change addresses the observed disabled-thinking parameter path. It does not resolve context-window exhaustion, upstream service failures, or incomplete SSE streams, and a short successful sample does not establish that the upstream can never return another 400
