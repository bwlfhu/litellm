# Anthropic streaming error status

A native Anthropic stream can start with HTTP 200 and terminate with an SSE error event. The HTTP status only describes the opened stream. The final request log must record a failure while retaining the usage and cost consumed before that event

The stream logging dispatcher now sends complete provider error frames through the existing failure logger. It first reassembles transport fragments, preserving usage even when message_start is split across reads. Normal completed streams keep the success path. Partial usage is retained when a client closes at the error frame

The regression test failed against the previous dispatcher because no failure callback ran. Updated interruption tests verify the corrected failure status and retain their usage and cost checks. This change does not retry requests, change upstream request parameters, or promise that an external provider will stop returning errors
