from typing import Final

import pytest

from litellm.litellm_core_utils.forwarding import StreamEnd


@pytest.mark.parametrize(
    ("chunks", "expected"),
    (
        ((b"data: [DO", b"NE]\r\n\r\n"), (True, False)),
        ((b'event: response.completed\ndata: {"type":"response.completed"}\n\n',), (True, False)),
        ((b'event: message_stop\ndata: {"type":"message_stop"}\n\n',), (True, False)),
        ((b'data: {"type":"message_start"}\n\n',), (False, False)),
        ((b'data: {"type":"response.failed"}\n\n',), (False, True)),
        ((b'data: {"error":{"code":"upstream_error"}}\n\ndata: [DONE]\n\n',), (True, True)),
    ),
)
def test_stream_end_comes_from_protocol_frames_not_http_headers(
    chunks: tuple[bytes, ...], expected: tuple[bool, bool]
) -> None:
    stream: Final = StreamEnd()
    for chunk in chunks:
        stream.feed(chunk)
    assert (stream.complete, stream.error) == expected
