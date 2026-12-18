from typing import Final

import pytest

from litellm.litellm_core_utils.forwarding import StreamEnd


@pytest.mark.parametrize(
    ("path", "chunks", "expected"),
    (
        ("/chat/completions", (b"data: [DO", b"NE]\r\n\r\n"), (True, False)),
        ("/responses", (b'event: response.completed\ndata: {"type":"response.completed"}\n\n',), (True, False)),
        ("/messages", (b'event: message_stop\ndata: {"type":"message_stop"}\n\n',), (True, False)),
        ("/messages", (b'data: {"type":"message_start"}\n\n',), (False, False)),
        ("/responses", (b'data: {"type":"response.failed"}\n\n',), (False, True)),
        ("/responses", (b'data: {"type":"response.incomplete"}\n\ndata: [DONE]\n\n',), (False, True)),
        ("/responses", (b"event:response.cancelled\ndata: {}\n\n",), (False, True)),
        ("/messages", (b"data: [DONE]\n\n",), (False, False)),
        ("/chat/completions", (b'data: {"error":{"code":"upstream_error"}}\n\ndata: [DONE]\n\n',), (True, True)),
    ),
)
def test_stream_end_comes_from_protocol_frames_not_http_headers(
    path: str, chunks: tuple[bytes, ...], expected: tuple[bool, bool]
) -> None:
    stream: Final = StreamEnd(path)
    for chunk in chunks:
        stream.feed(chunk)
    assert (stream.complete, stream.error) == expected
