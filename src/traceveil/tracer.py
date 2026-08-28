from __future__ import annotations

import ast
import linecache
import os
import sys
import threading
import time
import types

from traceveil.context import current_buffer
from traceveil.crypto import (
    _REDACTED,
    _redact_value,
    is_sensitive_name,
    redact_repr,
)

_SELF_FILE = os.path.abspath(__file__)


def _safe_repr(value, max_len: int = 200) -> str:
    try:
        result = repr(_redact_value(value))
    except Exception as exc:  # noqa: BLE001
        result = f"<unrepr-able: {exc.__class__.__name__}>"

    if len(result) > max_len:
        result = result[:max_len] + "...(truncated)"

    return result


def _capture_locals(frame, max_vars: int = 25) -> dict:
    out = {}
    local_items = list(frame.f_locals.items())

    for index, (name, value) in enumerate(local_items):
        if index >= max_vars:
            out["..."] = f"({len(local_items) - max_vars} more)"
            break

        if name.startswith("__"):
            continue
        out[name] = redact_repr(name, _safe_repr(value))
    return out


def _capture_globals(frame, extra_names: frozenset = frozenset()) -> dict:
    """
    Capture module-level values this frame either references (via
    f_code.co_names) or explicitly declared with `global` (via extra_names,
    from _GlobalDeclIndex) -- the latter matters because a name that's only
    ever *declared* global and never read/written elsewhere in the function
    body never lands in co_names, and would otherwise be invisible even
    though the person explicitly said "this function uses this global."
    """

    globals_dict = frame.f_globals
    captured = {}
    names = set(frame.f_code.co_names) | extra_names

    for name in names:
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
        captured[name] = redact_repr(name, _safe_repr(value))
    return captured


def _capture_source(filename: str, lineno: int) -> str:
    try:
        source = linecache.getline(filename, lineno).strip()

        if not source:
            return ""

        try:
            tree = ast.parse(source)
        except SyntaxError:
            return source

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and is_sensitive_name(target.id):
                        return f"{target.id} = {_REDACTED}"

            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and is_sensitive_name(node.target.id)
            ):
                return f"{node.target.id} = {_REDACTED}"

        return source

    except Exception:  # noqa: BLE001
        return ""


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


class _GlobalDeclIndex:
    """
    Maps (filename, function_first_lineno) -> set of names declared via a
    `global` statement directly inside that function (not in any nested
    function/class -- those get their own entry keyed to their own lineno).

    `global X` and `nonlocal X` compile to zero bytecode, so sys.settrace
    can never observe that line "executing" -- there's nothing to execute.
    This index exists purely so a declared name still shows up in captured
    globals from the function's first traceable line onward, even if the
    function never happens to read or write it anywhere else (which is the
    only other way a name would land in co_names and get noticed).
    """

    def __init__(self):
        self._cache: dict[str, dict[int, frozenset]] = {}

    def for_file(self, filename: str) -> dict[int, frozenset]:
        cached = self._cache.get(filename)
        if cached is not None:
            return cached

        result: dict[int, frozenset] = {}
        try:
            with open(filename, "r", encoding="utf-8") as f:
                source = f.read()
            tree = ast.parse(source, filename)
        except OSError, SyntaxError, UnicodeDecodeError:
            self._cache[filename] = result
            return result

        def collect(node, names):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.Global):
                    names.update(child.names)
                elif isinstance(
                    child,
                    (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda),
                ):
                    continue  # don't leak nested scopes' own `global` decls
                else:
                    collect(child, names)

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = set()
                collect(node, names)
                if names:
                    result[node.lineno] = frozenset(names)

        self._cache[filename] = result
        return result

    def declared_for(self, filename: str, first_lineno: int) -> frozenset:
        return self.for_file(filename).get(first_lineno, frozenset())


class RequestTracer:
    """
    sys.settrace based request execution tracer.

    Captures function calls, source lines (with a diff of what locals/
    globals actually changed since the previous line in that frame),
    declared-global visibility, if/elif/else branch outcomes, returns,
    and exceptions.
    """

    def __init__(
        self,
        trace_roots,
        capture_lines: bool = True,
        capture_branches: bool = True,
        diff_locals: bool = True,
        max_events: int = 5000,
    ):
        self.trace_roots = [os.path.abspath(path) for path in trace_roots]
        self.capture_lines = capture_lines
        self.capture_branches = capture_branches
        self.diff_locals = diff_locals
        self.max_events = max_events

        self._thread_state = threading.local()

        self._branch_index = _BranchIndex()
        self._global_index = _GlobalDeclIndex()

        self._pending_branch: dict[int, int] = {}
        # frame id -> last emitted {"local:x": repr, "global:A": repr, ...}
        self._last_snapshot: dict[int, dict] = {}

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

    def _clear_frame_state(self, frame):
        fid = id(frame)
        self._pending_branch.pop(fid, None)
        self._last_snapshot.pop(fid, None)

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

        buf.seq += 1
        buf.events.append({
            "seq": buf.seq,
            "type": "branch",
            "func": frame.f_code.co_name,
            "file": frame.f_code.co_filename,
            "line": test_lineno,
            "ts_ms": ts_ms,
            "data": {
                "condition": _capture_source(frame.f_code.co_filename, test_lineno),
                "result": result,
                "landed_at": current_line,
            },
        })

    def _capture_line_data(self, frame) -> dict:
        declared = self._global_index.declared_for(
            frame.f_code.co_filename, frame.f_code.co_firstlineno
        )
        locals_raw = _capture_locals(frame)
        globals_raw = _capture_globals(frame, extra_names=declared)

        if not self.diff_locals:
            return {
                "source": _capture_source(frame.f_code.co_filename, frame.f_lineno),
                "locals": locals_raw,
                "globals": globals_raw,
            }

        fid = id(frame)
        current = {f"local:{k}": v for k, v in locals_raw.items()}
        current.update({f"global:{k}": v for k, v in globals_raw.items()})

        previous = self._last_snapshot.get(fid, {})
        changed = {k: v for k, v in current.items() if previous.get(k) != v}
        self._last_snapshot[fid] = current

        return {
            "source": _capture_source(frame.f_code.co_filename, frame.f_lineno),
            "locals": {
                k[len("local:") :]: v
                for k, v in changed.items()
                if k.startswith("local:")
            },
            "globals": {
                k[len("global:") :]: v
                for k, v in changed.items()
                if k.startswith("global:")
            },
        }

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
            self._clear_frame_state(frame)  # defend against frame-id reuse
            buf.seq += 1
            arg_names = code.co_varnames[: code.co_argcount]
            args = {
                name: redact_repr(name, _safe_repr(frame.f_locals[name]))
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
                buf.events.append({
                    "seq": buf.seq,
                    "type": "line",
                    "func": code.co_name,
                    "file": code.co_filename,
                    "line": frame.f_lineno,
                    "ts_ms": ts_ms,
                    "data": self._capture_line_data(frame),
                })

            return self._trace

        # RETURN
        elif event == "return":
            self._clear_frame_state(frame)
            buf.seq += 1
            buf.events.append({
                "seq": buf.seq,
                "type": "return",
                "func": code.co_name,
                "file": code.co_filename,
                "line": frame.f_lineno,
                "ts_ms": ts_ms,
                "data": {"return_value": _safe_repr(arg)},
            })

            return None

        # EXCEPTION
        elif event == "exception":
            self._clear_frame_state(frame)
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
