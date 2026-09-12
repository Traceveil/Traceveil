from __future__ import annotations

import ast
import linecache
import math
import sys
from pathlib import Path

import pytest

from traceveil.context import RequestBuffer, current_buffer
from traceveil.crypto import _REDACTED
from traceveil.tracer import (
    _TRACEVEIL_ROOT,
    RequestTracer,
    _capture_locals,
    _capture_source,
    _FileIndex,
    _in_range,
    _redact_raise_source,
    _safe_repr,
    _target_contains_sensitive_name,
)

GLOBAL_SETTING = "visible"
GLOBAL_TOKEN = "hidden"

_TRACE_ROOTS = (str(Path(__file__).parent),)
MAX_SIZE = 100


class BrokenRepr:
    def __repr__(self):
        raise ValueError("boom")


def test_request_tracer_initializes_state():
    tracer = RequestTracer(
        trace_roots=("/app",),
        capture_lines=False,
        capture_branches=False,
        capture_globals=True,
        diff_locals=False,
        max_events=100,
        tool_id=4,
    )

    assert tracer.trace_roots == (Path("/app").resolve(),)
    assert tracer.capture_lines is False
    assert tracer.capture_branches is False
    assert tracer.capture_globals is True
    assert tracer.diff_locals is False
    assert tracer.max_events == 100

    assert tracer._tool_id == 4
    assert tracer._tool_name == "traceveil"

    assert isinstance(tracer._file_index, _FileIndex)
    assert tracer._pending_branch == {}
    assert tracer._last_snapshot == {}
    assert tracer._scope_cache == {}
    assert tracer._configured_code_ids == set()

    assert tracer._enable_count == 0


def test_request_tracer_initializes_default_options():
    tracer = RequestTracer(trace_roots=_TRACE_ROOTS)

    assert tracer.capture_lines is True
    assert tracer.capture_branches is True
    assert tracer.capture_globals is False
    assert tracer.diff_locals is True
    assert tracer.max_events == 5000
    assert tracer._tool_id == 3


def test_request_tracer_does_not_capture_globals_by_default():
    tracer = RequestTracer(trace_roots=_TRACE_ROOTS)

    assert tracer.capture_globals is False

    def traced_function():
        return MAX_SIZE

    buffer = RequestBuffer(request_id="req-1")
    token = current_buffer.set(buffer)

    try:
        tracer.enable()
        assert traced_function() == MAX_SIZE
    finally:
        tracer.disable()
        current_buffer.reset(token)

    line_events = [
        event
        for event in buffer.events
        if event["type"] == "line" and event["func"] == "traced_function"
    ]

    assert line_events
    assert all(event["data"]["globals"] == {} for event in line_events)


def test_request_tracer_captures_globals_when_enabled():
    tracer = RequestTracer(
        trace_roots=_TRACE_ROOTS,
        capture_globals=True,
    )

    def traced_function():
        return MAX_SIZE

    buffer = RequestBuffer(request_id="req-1")
    token = current_buffer.set(buffer)

    try:
        tracer.enable()
        assert traced_function() == MAX_SIZE
    finally:
        tracer.disable()
        current_buffer.reset(token)

    line_events = [
        event
        for event in buffer.events
        if event["type"] == "line" and event["func"] == "traced_function"
    ]

    assert line_events
    assert any(
        event["data"]["globals"].get("MAX_SIZE") == repr(MAX_SIZE)
        for event in line_events
    )


def test_request_tracer_enable_disable_is_reference_counted(monkeypatch):
    tracer = RequestTracer(trace_roots=_TRACE_ROOTS)

    install_calls = 0
    uninstall_calls = 0

    def install():
        nonlocal install_calls
        install_calls += 1

    def uninstall():
        nonlocal uninstall_calls
        uninstall_calls += 1

    monkeypatch.setattr(tracer, "_install_monitoring", install)
    monkeypatch.setattr(tracer, "_uninstall_monitoring", uninstall)

    tracer.enable()
    tracer.enable()

    assert tracer._enable_count == 2
    assert install_calls == 1
    assert uninstall_calls == 0

    tracer.disable()

    assert tracer._enable_count == 1
    assert install_calls == 1
    assert uninstall_calls == 0

    tracer.disable()

    assert tracer._enable_count == 0
    assert install_calls == 1
    assert uninstall_calls == 1


def test_request_tracer_disable_does_not_underflow():
    tracer = RequestTracer(trace_roots=_TRACE_ROOTS)

    tracer.disable()
    tracer.disable()

    assert tracer._enable_count == 0


def test_request_tracer_disables_out_of_scope_code_without_configuring_events(
    tmp_path: Path,
):
    tracer = RequestTracer(trace_roots=_TRACE_ROOTS)

    source_path = tmp_path / "branches.py"
    source_path.write_text("def external_function():\n    return 42\n")

    code = compile(source_path.read_text(), str(source_path), "exec")
    namespace = {}
    exec(code, namespace)  # noqa: S102

    code_obj = namespace["external_function"].__code__

    assert not tracer._in_scope(code_obj.co_filename)

    result = tracer._on_py_start(code_obj, 0)

    assert result is sys.monitoring.DISABLE
    assert id(code_obj) not in tracer._configured_code_ids


def test_request_tracer_records_complex_branching(tmp_path: Path):

    tracer = RequestTracer(trace_roots=_TRACE_ROOTS)

    def complex_branch(value: int) -> str:
        if value > 10:
            result = "large"
        elif value > 5:
            result = "medium"
        else:
            result = "small"

        if result == "large":
            result += "-nested"

        return result

    def trace_call(value: int) -> list[dict]:
        buffer = RequestBuffer(request_id=f"req-{value}")
        token = current_buffer.set(buffer)

        try:
            tracer.enable()
            result = complex_branch(value)
        finally:
            tracer.disable()
            current_buffer.reset(token)

        assert result in {"large-nested", "medium", "small"}

        return [
            event
            for event in buffer.events
            if event["type"] == "branch" and event["func"] == "complex_branch"
        ]

    large = trace_call(20)
    large_results = [
        (
            event["data"]["condition"],
            event["data"]["result"],
        )
        for event in large
    ]
    assert large_results == [
        (
            "if value > 10:",
            "true",
        ),
        (
            'if result == "large":',
            "true",
        ),
    ]

    medium = trace_call(8)
    medium_results = [
        (
            event["data"]["condition"],
            event["data"]["result"],
        )
        for event in medium
    ]
    assert medium_results == [
        (
            "if value > 10:",
            "false_to_elif",
        ),
        (
            "elif value > 5:",
            "true",
        ),
        (
            'if result == "large":',
            "false",
        ),
    ]

    small = trace_call(2)
    small_results = [
        (
            event["data"]["condition"],
            event["data"]["result"],
        )
        for event in small
    ]
    assert small_results == [
        (
            "if value > 10:",
            "false_to_elif",
        ),
        (
            "elif value > 5:",
            "false_to_else",
        ),
        (
            'if result == "large":',
            "false",
        ),
    ]


def test_safe_repr_redacts_handles_errors_and_truncates():
    assert _safe_repr({"api_token": "abc"}) == "{'api_token': '***REDACTED***'}"
    assert _safe_repr(BrokenRepr()) == "<unrepr-able: ValueError>"
    assert _safe_repr("abcdef", max_len=5) == "'abcd...(truncated)"


def test_capture_locals_redacts_sensitive_names_and_skips_dunders():

    def capture_locals():
        username = "ada"
        password = "hidden"
        __dunder = "skip me"
        print(username, password, __dunder)

        frame = sys._getframe()
        return _capture_locals(frame)

    captured = capture_locals()

    assert captured["username"] == "'ada'"
    assert captured["password"] == _REDACTED
    assert "__dunder" not in captured


def test_capture_source_redacts_sensitive_assignment_targets(tmp_path: Path):

    source_path = tmp_path / "sample_source.py"
    source_path.write_text(
        "password = 'hidden'\n"
        "username = 'Ada'\n"
        "username, password = values\n"
        "[username, (token, password)] = values\n"
        "*password, username = values\n"
        "password: str = 'hidden'\n"
        "obj.password = 'hidden'\n"
        "obj.username = 'Ada'\n"
        "id += 10\n"
        "password += 'secret'\n"
        "if True:\n"
        "return JSONResponse(\n",
        encoding="utf-8",
    )
    linecache.clearcache()

    assert _capture_source(str(source_path), 1) == f"password = {_REDACTED}"
    assert _capture_source(str(source_path), 2) == "username = 'Ada'"
    assert _capture_source(str(source_path), 3) == f"username, password = {_REDACTED}"
    assert (
        _capture_source(str(source_path), 4)
        == f"[username, (token, password)] = {_REDACTED}"
    )
    assert _capture_source(str(source_path), 5) == f"*password, username = {_REDACTED}"
    assert _capture_source(str(source_path), 6) == f"password: str = {_REDACTED}"
    assert _capture_source(str(source_path), 7) == f"obj.password = {_REDACTED}"
    assert _capture_source(str(source_path), 8) == "obj.username = 'Ada'"
    assert _capture_source(str(source_path), 9) == "id += 10"
    assert _capture_source(str(source_path), 10) == f"password += {_REDACTED}"
    assert _capture_source(str(source_path), 11) == "if True:"
    assert _capture_source(str(source_path), 12) == "return JSONResponse("


def test__target_contains_sensitive_name_handles_nested_targets():

    assert _target_contains_sensitive_name(
        ast.parse("password = value").body[0].targets[0]
    )
    assert _target_contains_sensitive_name(
        ast.parse("username, password = value").body[0].targets[0]
    )
    assert _target_contains_sensitive_name(
        ast.parse("[username, (token, password)] = value").body[0].targets[0]
    )
    assert _target_contains_sensitive_name(
        ast.parse("*password, username = value").body[0].targets[0].elts[0]
    )
    assert _target_contains_sensitive_name(
        ast.parse("obj.password = value").body[0].targets[0]
    )
    assert not _target_contains_sensitive_name(
        ast.parse("username = value").body[0].targets[0]
    )
    assert not _target_contains_sensitive_name(
        ast.parse("obj.username = value").body[0].targets[0]
    )


def test_file_index_finds_branches_and_caches_result(tmp_path: Path):
    source_path = tmp_path / "branches.py"

    source_path.write_text(
        "\n"
        "def choose(value):\n"
        "    if value > 0:\n"
        "        return 'positive'\n"
        "    else:\n"
        "        a = 10\n"
        "        return 'other'\n"
        "\n"
        "    if value == 2:\n"
        "        return 'two'\n"
        "    elif value == 3:\n"
        "        return 'three'\n",
        encoding="utf-8",
    )

    index = _FileIndex()

    first = index.for_file(str(source_path))
    second = index.for_file(str(source_path))

    assert first is second

    # branches[lineno]
    assert first.branches[3] == {
        "if": (4, 4),
        "else": (6, 7),
        "elif": None,
    }
    assert first.branches[9] == {
        "if": (10, 10),
        "else": None,
        "elif": (11, 12),
    }


# def test_file_index_finds_return_lines(tmp_path: Path):
#     source_path = tmp_path / "returns.py"

#     source_path.write_text(
#         "def simple():\n"
#         "    value = 1\n"
#         "    return value\n"
#         "\n"
#         "def multiline():\n"
#         "    value = 1\n"
#         "    return SomeResponse(\n"
#         "        value=value,\n"
#         "    )\n",
#         encoding="utf-8",
#     )

#     index = _FileIndex()
#     data = index.for_file(str(source_path))
#     assert data.return_lines == {3, 7}


def test_file_index_tracks_global_declarations_without_nested_leaks(tmp_path: Path):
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

    index = _FileIndex()
    data = index.for_file(str(source_path))

    assert data.global_declarations[1] == frozenset({"SHARED"})
    assert data.global_declarations[3] == frozenset({"INNER_ONLY"})
    assert data.global_declarations[8] == frozenset({"ASYNC_SHARED"})

    assert "INNER_ONLY" not in data.global_declarations[1]


def test_global_decl_index_uses_decorator_line_for_decorated_functions(tmp_path: Path):
    source_path = tmp_path / "globals.py"
    source_path.write_text(
        "def decorator(func):\n"
        "    return func\n"
        "\n"
        "@decorator\n"
        "def decorated():\n"
        "    global SHARED\n"
        "    return SHARED\n",
        encoding="utf-8",
    )

    index = _FileIndex()
    file_index = index.for_file(str(source_path))

    assert file_index.global_declarations[4] == frozenset({"SHARED"})


def test_file_index_returns_empty_data_for_missing_file(tmp_path: Path):
    index = _FileIndex()

    data = index.for_file(str(tmp_path / "missing.py"))

    assert data.branches == {}
    assert data.global_declarations == {}
    # assert data.return_lines == set()


def test_in_range_handles_present_and_missing_ranges():
    assert _in_range(3, (1, 5))
    assert not _in_range(6, (1, 5))
    assert not _in_range(3, None)


def test_request_tracer_records_calls_lines_branches_returns_and_redacts_args():
    tracer = RequestTracer(trace_roots=_TRACE_ROOTS, max_events=100)

    buffer = RequestBuffer("req-1")
    token = current_buffer.set(buffer)

    tracer.enable()

    def helper_for_global_capture(value, password="hidden"):
        local_value = value + 1

        if local_value > 2:
            result = GLOBAL_SETTING
        else:
            result = "low"

        return result, password

    try:
        assert helper_for_global_capture(2, password="secret") == (
            GLOBAL_SETTING,
            "secret",
        )
    finally:
        tracer.disable()
        current_buffer.reset(token)

    events = [
        event for event in buffer.events if event["func"] == "helper_for_global_capture"
    ]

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

    # Anonymous return values preserve their original representation because
    # the `return` trace event only receives the evaluated value. The original
    # sensitive variable name (result, password) is no longer available, so the tracer
    # only sees `('visible', 'secret')`.
    assert events[-1]["data"]["return_value"] == (f"('{GLOBAL_SETTING}', 'secret')")

    assert all(event["seq"] > 0 for event in events)
    assert all(math.isfinite(event["ts_ms"]) for event in events)


def test_request_tracer_redacts_sensitive_return_values():
    tracer = RequestTracer(trace_roots=_TRACE_ROOTS, max_events=100)

    buffer = RequestBuffer("req-2")
    token = current_buffer.set(buffer)

    tracer.enable()

    def helper_for_redacted_return():
        return {
            "username": "ada",
            "password": "secret",
            "api_key": "hidden-key",
        }

    try:
        helper_for_redacted_return()
    finally:
        tracer.disable()
        current_buffer.reset(token)

    events = [
        event
        for event in buffer.events
        if event["func"] == "helper_for_redacted_return"
    ]

    return_event = next(event for event in events if event["type"] == "return")

    assert return_event["data"]["return_value"] == (
        "{'username': 'ada', 'password': '***REDACTED***', 'api_key': '***REDACTED***'}"
    )


def helper_that_raises():
    raise RuntimeError("boom")


def test_request_tracer_records_exception_events_and_clears_trace():
    tracer = RequestTracer(trace_roots=_TRACE_ROOTS, max_events=100)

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
        if (event["func"] == "helper_that_raises" and event["type"] == "exception")
    ]

    assert exception_events

    assert exception_events[0]["data"] == {
        "exc_type": "RuntimeError",
        "exc_value": "('boom',)",
    }


def test_redact_raise_source_redacts_exception_arguments():
    source = 'raise RuntimeError({"password": "secret"})'
    tree = ast.parse(source)
    raise_node = tree.body[0]

    assert isinstance(raise_node, ast.Raise)
    assert _redact_raise_source(source, raise_node.exc) == (
        f"raise RuntimeError({_REDACTED})"
    )


def test_redact_raise_source_returns_source_for_raise_without_arguments():
    source = "raise RuntimeError"
    tree = ast.parse(source)
    raise_node = tree.body[0]

    assert isinstance(raise_node, ast.Raise)
    assert _redact_raise_source(source, raise_node.exc) == source


def test_redact_raise_source_preserves_existing_exception_variable():
    source = "raise exc"
    tree = ast.parse(source)
    raise_node = tree.body[0]

    assert isinstance(raise_node, ast.Raise)
    assert _redact_raise_source(source, raise_node.exc) == source


def helper_with_many_lines():
    total = 0

    for number in range(3):
        total += number

    return total


def test_request_tracer_stops_when_event_cap_is_reached():
    tracer = RequestTracer(trace_roots=_TRACE_ROOTS, max_events=1)

    buffer = RequestBuffer("req-1")
    token = current_buffer.set(buffer)

    tracer.enable()

    try:
        assert helper_with_many_lines() == 3
    finally:
        tracer.disable()
        current_buffer.reset(token)

    assert len(buffer.events) == 1
    assert buffer.events[0]["type"] == "call"

    with pytest.raises(IndexError, match="list index out of range"):
        assert buffer.events[1] is None

    assert buffer.truncated is True


def test_trace_roots_dot_does_trace_local_file(tmp_path: Path):
    local_file = tmp_path / "local_file.py"
    local_file.write_text("print('hello')", encoding="utf-8")

    tracer = RequestTracer(trace_roots=(str(tmp_path),))

    assert tracer._in_scope(str(local_file))


def test_trace_roots_exclude_virtual_environment():
    import site

    tracer = RequestTracer(trace_roots=(".",))

    assert not tracer._in_scope(
        site.getsitepackages()[0] + "/fastapi" + "/routing.py"
    )  # site.getsitepackages()[0] = /home/user/request_tracer/.venv/lib/python3.14/site-packages
    assert not tracer._in_scope(
        site.getusersitepackages() + "/fastapi" + "/routing.py"
    )  # site.getusersitepackages() = /home/user/.local/lib/python3.14/site-packages


def test_traceveil_package_is_excluded_from_tracing():
    tracer = RequestTracer(trace_roots=(".",))

    tracer_file = _TRACEVEIL_ROOT / "tracer.py"

    assert not tracer._in_scope(str(tracer_file))
