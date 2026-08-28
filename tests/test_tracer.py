from __future__ import annotations

import linecache
import math
import sys
from pathlib import Path

import pytest

from traceveil.context import RequestBuffer, current_buffer
from traceveil.crypto import _REDACTED
from traceveil.tracer import (
    RequestTracer,
    _BranchIndex,
    _capture_locals,
    _capture_source,
    _GlobalDeclIndex,
    _in_range,
    _safe_repr,
)

GLOBAL_SETTING = "visible"
GLOBAL_TOKEN = "hidden"


class BrokenRepr:
    def __repr__(self):
        raise ValueError("boom")


def helper_for_capture_locals():
    username = "ada"
    password = "hidden"
    __dunder = "skip me"
    frame = sys._getframe()
    return _capture_locals(frame), (username, password, __dunder)


def helper_for_global_capture(value, password="hidden"):
    local_value = value + 1
    if local_value > 2:
        result = GLOBAL_SETTING
    else:
        result = "low"
    return result, password


def helper_that_raises():
    raise RuntimeError("boom")


def helper_with_many_lines():
    total = 0
    for number in range(3):
        total += number
    return total


def test_safe_repr_redacts_handles_errors_and_truncates():
    assert _safe_repr({"api_token": "abc"}) == "{'api_token': '***REDACTED***'}"
    assert _safe_repr(BrokenRepr()) == "<unrepr-able: ValueError>"
    assert _safe_repr("abcdef", max_len=5) == "'abcd...(truncated)"


def test_capture_locals_redacts_sensitive_names_and_skips_dunders():
    captured, _dunder = helper_for_capture_locals()

    assert captured["username"] == "'ada'"
    assert captured["password"] == _REDACTED
    assert "__dunder" not in captured


def test_capture_source_redacts_sensitive_assignments_and_returns_plain_source(
    tmp_path: Path,
):
    source_path = tmp_path / "sample_source.py"
    source_path.write_text(
        "password = 'hidden'\n"
        "display_name = 'Ada'\n"
        "if True:\n",
        encoding="utf-8",
    )
    linecache.clearcache()

    assert _capture_source(str(source_path), 1) == f"password = {_REDACTED}"
    assert _capture_source(str(source_path), 2) == "display_name = 'Ada'"
    assert _capture_source(str(source_path), 3) == "if True:"
    assert _capture_source(str(source_path), 99) == ""


def test_branch_index_finds_true_false_ranges_and_ignores_missing_files(
    tmp_path: Path,
):
    source_path = tmp_path / "branches.py"
    source_path.write_text(
        "\n"
        "def choose(value):\n"
        "    if value > 0:\n"
        "        return 'positive'\n"
        "    else:\n"
        "        return 'other'\n"
        "\n"
        "    if value == 2:\n"
        "        return 'two'\n"
        "    elif value == 3:\n"
        "        return 'three'\n",
        encoding="utf-8",
    )

    index = _BranchIndex()

    assert index.for_file(str(source_path))[3] == {
        "true": (4, 4),
        "false": (6, 6),
    }
    assert index.for_file(str(source_path))[8] == {
        "true": (9, 9),
        "false": None,
    }
    assert index.for_file(str(source_path)) is index.for_file(str(source_path))
    assert index.for_file(str(tmp_path / "missing.py")) == {}


def test_global_decl_index_tracks_function_scope_without_nested_leaks(
    tmp_path: Path,
):
    source_path = tmp_path / "globals.py"
    source_path.write_text(
        "def outer():\n"
        "    global SHARED\n"
        "    def inner():\n"
        "        global INNER_ONLY\n"
        "        return INNER_ONLY\n"
        "    return SHARED\n"
        "\n"
        "async def coro():\n"
        "    global ASYNC_SHARED\n"
        "    return ASYNC_SHARED\n",
        encoding="utf-8",
    )

    index = _GlobalDeclIndex()

    assert index.declared_for(str(source_path), 1) == frozenset({"SHARED"})
    assert index.declared_for(str(source_path), 8) == frozenset({"ASYNC_SHARED"})
    assert "INNER_ONLY" not in index.declared_for(str(source_path), 1)
    assert index.declared_for(str(source_path), 99) == frozenset()


def test_in_range_handles_present_and_missing_ranges():
    assert _in_range(3, (1, 5))
    assert not _in_range(6, (1, 5))
    assert not _in_range(3, None)


def test_request_tracer_records_calls_lines_branches_returns_and_redacts_args():
    tracer = RequestTracer([Path(__file__).parent], max_events=100)
    buffer = RequestBuffer("req-1")
    token = current_buffer.set(buffer)

    tracer.enable()
    try:
        assert helper_for_global_capture(2, password="secret") == (
            GLOBAL_SETTING,
            "secret",
        )
    finally:
        tracer.disable()
        current_buffer.reset(token)

    events = [event for event in buffer.events if event["func"] == "helper_for_global_capture"]
    event_types = [event["type"] for event in events]

    assert event_types[0] == "call"
    assert "line" in event_types
    assert "branch" in event_types
    assert event_types[-1] == "return"
    assert events[0]["data"]["args"] == {
        "value": "2",
        "password": _REDACTED,
    }
    assert any(
        event["type"] == "branch" and event["data"]["result"] == "true"
        for event in events
    )
    assert events[-1]["data"]["return_value"] == f"('{GLOBAL_SETTING}', 'secret')"
    assert all(event["seq"] > 0 for event in events)
    assert all(math.isfinite(event["ts_ms"]) for event in events)


def test_request_tracer_records_exception_events_and_clears_trace():
    tracer = RequestTracer([Path(__file__).parent], max_events=100)
    buffer = RequestBuffer("req-1")
    token = current_buffer.set(buffer)

    tracer.enable()
    try:
        with pytest.raises(RuntimeError, match="boom"):
            helper_that_raises()
    finally:
        tracer.disable()
        current_buffer.reset(token)

    exception_events = [
        event
        for event in buffer.events
        if event["func"] == "helper_that_raises" and event["type"] == "exception"
    ]

    assert exception_events
    assert exception_events[0]["data"] == {
        "exc_type": "RuntimeError",
        "exc_value": "RuntimeError('boom')",
    }


def test_request_tracer_stops_when_event_cap_is_reached():
    tracer = RequestTracer([Path(__file__).parent], max_events=1)
    buffer = RequestBuffer("req-1")
    token = current_buffer.set(buffer)

    tracer.enable()
    try:
        assert helper_with_many_lines() == 3
    finally:
        tracer.disable()
        current_buffer.reset(token)

    assert len(buffer.events) == 1
    assert buffer.truncated is True
