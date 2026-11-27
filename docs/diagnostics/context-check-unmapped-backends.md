# Context checks for unmapped backends

A route can declare max_input_tokens while its custom backend is absent from the provider catalog. Router model-info resolution then raises ModelNotMappedError. Previously the pre-call limit resolver returned None and discarded the route's explicit input limit, allowing an oversized request to reach the provider

The resolver now uses a positive integer max_input_tokens from the deployment metadata when catalog resolution fails. Normal catalog resolution and discovered limits keep their previous behavior. No message history is truncated by the gateway. The client receives ContextWindowExceededError and can compact its history before trying a smaller request

The new regression failed twice on the previous resolver. The updated model-cost isolation suite passed 595 cases. Input token counting remains an estimate and unsupported content types can still make the existing counter fail open. This change does not establish exact equivalence with every upstream tokenizer
