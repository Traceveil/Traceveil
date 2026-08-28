from __future__ import annotations

from traceveil.context import RequestBuffer, current_buffer


def test_current_buffer_defaults_to_none():
    assert current_buffer.get() is None


def test_current_buffer_can_be_set_and_reset():
    buffer = RequestBuffer("req-1")

    token = current_buffer.set(buffer)
    try:
        assert current_buffer.get() is buffer
    finally:
        current_buffer.reset(token)

    assert current_buffer.get() is None


def test_request_buffer_initializes_empty_trace_state():
    buffer = RequestBuffer("req-1")

    assert buffer.request_id == "req-1"
    assert buffer.events == []
    assert buffer.seq == 0
    assert buffer.truncated is False
    assert isinstance(buffer.start_perf, float)
