from __future__ import annotations

import ast
import linecache
import os
import sys
import threading
import time
import types

from request_tracer.context import current_buffer

_SELF_FILE = os.path.abspath(__file__)


# SAFE REPRESENTATION
def _safe_repr(value, max_len: int = 200) -> str:
    try:
        result = repr(value)
    except Exception as exc:
        result = f"<unrepr-able: {exc.__class__.__name__}>"

    if len(result) > max_len:
        result = result[:max_len] + "...(truncated)"

    return result


def _capture_locals(frame, max_vars: int = 25) -> dict:
    """
    Capture local variables only.
    """

    out = {}

    local_items = list(frame.f_locals.items())

    for index, (name, value) in enumerate(local_items):
        if index >= max_vars:
            out["..."] = f"({len(local_items) - max_vars} more)"
            break

        if name.startswith("__"):
            continue

        out[name] = _safe_repr(value)

    return out


def _capture_globals(frame) -> dict:
    """
    Capture all useful module-level/global values referenced
    by the current function.

    Globals are determined from frame.f_code.co_names.

    Modules, functions, classes, and names shadowed by locals
    are ignored.
    """

    globals_dict = frame.f_globals
    captured = {}

    for name in frame.f_code.co_names:
        if name.startswith("__"):
            continue

        if name not in globals_dict:
            continue

        # Do not duplicate local variables.
        if name in frame.f_locals:
            continue

        value = globals_dict[name]

        # Skip modules, functions, and classes.
        if isinstance(value, (types.ModuleType, types.FunctionType, type)):
            continue

        captured[name] = _safe_repr(value)

    return captured


# SOURCE CODE
def _capture_source(filename: str, lineno: int) -> str:
    """
    Return the actual Python source code for the executed line.
    """

    try:
        source = linecache.getline(filename, lineno)

        return source.strip()

    except Exception:
        return ""


# LINE DATA
def _capture_line_data(frame) -> dict:
    """
    Build the exact structure consumed by the Trace Viewer.
    """

    return {
        "source": _capture_source(frame.f_code.co_filename, frame.f_lineno),
        "locals": _capture_locals(frame),
        "globals": _capture_globals(frame),
    }


# AST HELPERS
def _end_line(stmt) -> int:
    return getattr(stmt, "end_lineno", stmt.lineno)


class _BranchIndex:
    """
    Static, per-file map of every if/elif decision point.

    The tracer does NOT re-evaluate conditions.

    It observes which source line executes next and determines
    whether execution entered the true body, else body, or
    continued to another branch.
    """

    def __init__(self):
        self._cache: dict[str, dict[int, dict]] = {}

    def for_file(self, filename: str) -> dict[int, dict]:

        cached = self._cache.get(filename)

        if cached is not None:
            return cached

        branches: dict[int, dict] = {}

        try:
            with open(filename, "r", encoding="utf-8") as file:
                source = file.read()

            tree = ast.parse(source, filename)

        except OSError, SyntaxError, UnicodeDecodeError:
            self._cache[filename] = branches
            return branches

        for node in ast.walk(tree):
            if not isinstance(node, ast.If) or not node.body:
                continue

            true_range = (
                node.body[0].lineno,
                max(_end_line(statement) for statement in node.body),
            )

            false_range = None

            # A chained elif is represented as an If inside
            # orelse, so don't treat it as the parent's else.
            if node.orelse and not (
                len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If)
            ):
                false_range = (
                    node.orelse[0].lineno,
                    max(_end_line(statement) for statement in node.orelse),
                )

            branches[node.lineno] = {"true": true_range, "false": false_range}

        self._cache[filename] = branches

        return branches


def _in_range(lineno: int, rng) -> bool:
    return rng is not None and rng[0] <= lineno <= rng[1]


class RequestTracer:
    """
    sys.settrace based request execution tracer.

    Captures:

    - function calls
    - source lines
    - local values
    - ONE global value
    - branches
    - returns
    - exceptions
    """

    def __init__(
        self,
        trace_roots,
        capture_lines: bool = True,
        capture_branches: bool = True,
        max_events: int = 5000,
    ):
        self.trace_roots = [os.path.abspath(path) for path in trace_roots]

        self.capture_lines = capture_lines
        self.capture_branches = capture_branches
        self.max_events = max_events

        self._thread_state = threading.local()

        self._branch_index = _BranchIndex()

        # frame id -> branch test line
        self._pending_branch: dict[int, int] = {}

    def enable(self):

        count = getattr(self._thread_state, "count", 0)

        if count == 0:
            sys.settrace(self._trace)

        self._thread_state.count = count + 1

    def disable(self):
        count = max(getattr(self._thread_state, "count", 0) - 1, 0)
        self._thread_state.count = count

        if count == 0:
            sys.settrace(None)

    def _in_scope(self, filename: str) -> bool:

        if not filename:
            return False

        # Don't trace pseudo files.
        if filename[0] == "<":
            return False

        # Never trace this tracer itself.
        if filename == _SELF_FILE:
            return False

        filename = os.path.abspath(filename)

        return any(filename.startswith(root) for root in self.trace_roots)

    def _resolve_pending_branch(self, frame, buf, ts_ms):
        """
        Resolve the previous if/elif test by looking at
        where execution actually landed.
        """

        frame_id = id(frame)

        test_lineno = self._pending_branch.pop(frame_id, None)

        if test_lineno is None:
            return

        branches = self._branch_index.for_file(frame.f_code.co_filename)

        info = branches.get(test_lineno)

        if info is None:
            return

        current_line = frame.f_lineno

        if _in_range(current_line, info["true"]):
            result = "true"

        elif _in_range(current_line, info["false"]):
            result = "false_to_else"

        else:
            result = "false"

        condition_source = _capture_source(frame.f_code.co_filename, test_lineno)

        buf.seq += 1

        buf.events.append({
            "seq": buf.seq,
            "type": "branch",
            "func": frame.f_code.co_name,
            "file": frame.f_code.co_filename,
            "line": test_lineno,
            "ts_ms": ts_ms,
            "data": {
                "condition": condition_source,
                "result": result,
                "landed_at": current_line,
            },
        })

    def _trace(self, frame, event, arg):
        buf = current_buffer.get()

        if buf is None or buf.truncated:
            return None

        # Event cap.
        if len(buf.events) >= self.max_events:
            buf.truncated = True

            return None

        # Ignore frames outside our application.
        if not self._in_scope(frame.f_code.co_filename):
            return self._trace if event == "call" else None

        ts_ms = (time.perf_counter() - buf.start_perf) * 1000

        code = frame.f_code

        # FUNCTION CALL
        if event == "call":
            self._pending_branch.pop(id(frame), None)

            buf.seq += 1

            arg_names = code.co_varnames[: code.co_argcount]

            args = {
                name: _safe_repr(frame.f_locals[name])
                for name in arg_names
                if name in frame.f_locals
            }

            buf.events.append({
                "seq": buf.seq,
                "type": "call",
                "func": code.co_name,
                "file": code.co_filename,
                "line": frame.f_lineno,
                "ts_ms": ts_ms,
                "data": {"args": args},
            })

            return self._trace

        # SOURCE LINE
        elif event == "line":
            # Resolve previous branch
            if self.capture_branches:
                self._resolve_pending_branch(frame, buf, ts_ms)

                branches = self._branch_index.for_file(code.co_filename)

                if frame.f_lineno in branches:
                    self._pending_branch[id(frame)] = frame.f_lineno

            # Capture source line
            if self.capture_lines:
                buf.seq += 1

                line_data = _capture_line_data(frame)

                buf.events.append({
                    "seq": buf.seq,
                    "type": "line",
                    "func": code.co_name,
                    "file": code.co_filename,
                    "line": frame.f_lineno,
                    "ts_ms": ts_ms,
                    "data": line_data,
                })

            return self._trace

        # RETURN
        elif event == "return":
            self._pending_branch.pop(id(frame), None)

            buf.seq += 1

            buf.events.append({
                "seq": buf.seq,
                "type": "return",
                "func": code.co_name,
                "file": code.co_filename,
                "line": frame.f_lineno,
                "ts_ms": ts_ms,
                "data": {
                    "return_value": _safe_repr(arg),
                },
            })

            return None

        # EXCEPTION
        elif event == "exception":
            self._pending_branch.pop(id(frame), None)

            buf.seq += 1

            exc_type, exc_value, _tb = arg

            buf.events.append({
                "seq": buf.seq,
                "type": "exception",
                "func": code.co_name,
                "file": code.co_filename,
                "line": frame.f_lineno,
                "ts_ms": ts_ms,
                "data": {
                    "exc_type": exc_type.__name__,
                    "exc_value": _safe_repr(exc_value),
                },
            })

            return self._trace

        return self._trace
