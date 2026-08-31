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
    """Safely convert a value to a bounded, redacted representation.

    Values are passed through the redaction layer before ``repr()`` is
    generated. Objects whose ``repr`` implementation raises an exception
    are represented using their exception type instead.

    Args:
        value: Value to represent.
        max_len: Maximum length of the resulting representation.

    Returns:
        A redacted, safely represented, and optionally truncated string.
    """
    try:
        result = repr(_redact_value(value))
    except Exception as exc:  # noqa: BLE001
        result = f"<unrepr-able: {exc.__class__.__name__}>"

    if len(result) > max_len:
        result = result[:max_len] + "...(truncated)"

    return result


def _capture_locals(frame, max_vars: int = 25) -> dict:
    """Capture and redact local variables from a stack frame.

    Dunder variables are skipped and sensitive variable names are
    automatically redacted.

    Args:
        frame: Python frame whose local variables should be captured.
        max_vars: Maximum number of local variables to capture.

    Returns:
        A mapping of local variable names to their safe representations.
    """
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
    """Capture relevant module-level values used by a stack frame.

    Only globals referenced by the frame's code or explicitly supplied
    through ``extra_names`` are considered. Modules, functions, classes,
    dunder names, and variables already present in locals are excluded.

    Captured values are passed through the redaction layer.

    Args:
        frame: Python frame whose globals should be inspected.
        extra_names: Additional global names to capture.

    Returns:
        A mapping of captured global names to safe representations.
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


def _target_contains_sensitive_name(target: ast.AST) -> bool:
    """Return whether an assignment target contains a sensitive name.

    Recursively inspects nested assignment targets such as tuple unpacking,
    list unpacking, and attribute assignments.

    Args:
        target: AST assignment target to inspect.

    Returns:
        True when the target contains a sensitive variable or attribute name.
    """
    if isinstance(target, ast.Name):
        return is_sensitive_name(target.id)

    if isinstance(target, ast.Attribute):
        return is_sensitive_name(target.attr)

    if isinstance(target, (ast.Tuple, ast.List)):
        return any(_target_contains_sensitive_name(element) for element in target.elts)

    if isinstance(target, ast.Starred):
        return _target_contains_sensitive_name(target.value)

    return False


def _redact_raise_source(source: str, exc: ast.AST) -> str:
    """Redact the value passed to an exception in a raise statement."""
    if not isinstance(exc, ast.Call):
        return source

    if not exc.args and not exc.keywords:
        return source

    exception_name = ast.unparse(exc.func)

    return f"raise {exception_name}({_REDACTED})"


def _capture_source(filename: str, lineno: int) -> str:
    """Return traced source with sensitive assignment values redacted.

    Assignment targets are recursively inspected so sensitive names are
    detected in simple assignments, tuple/list unpacking, starred targets,
    and attribute assignments.

    Args:
        filename: Path to the Python source file.
        lineno: Line number whose source should be captured.

    Returns:
        The source line with sensitive assignment values replaced by the
        redaction marker, or the original source line when it cannot be
        parsed independently (e.g., ``if True:`` is a valid part of a statement
        but cannot be parsed as a standalone line). Returns an empty string when the
        source cannot be retrieved.
    """
    try:
        source = linecache.getline(filename, lineno).strip()

        if not source:
            return ""

        try:
            tree = ast.parse(source)
        except SyntaxError:
            # A single traced line may be an incomplete Python statement.
            return source

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                if any(
                    _target_contains_sensitive_name(target) for target in node.targets
                ):
                    return source.split("=", 1)[0].rstrip() + f" = {_REDACTED}"

            elif isinstance(node, ast.AnnAssign):
                if _target_contains_sensitive_name(node.target):
                    return source.split("=", 1)[0].rstrip() + f" = {_REDACTED}"

            elif isinstance(node, ast.AugAssign) and _target_contains_sensitive_name(
                node.target
            ):
                return source.split("=", 1)[0].rstrip() + f" {_REDACTED}"
            elif isinstance(node, ast.Raise) and node.exc is not None:
                return _redact_raise_source(source, node.exc)
        return source

    except Exception:  # noqa: BLE001
        return ""


def _end_line(stmt) -> int:
    """Return the final source line occupied by an AST statement."""
    return getattr(stmt, "end_lineno", stmt.lineno)


class _FileIndexData:
    """Cached AST metadata for a single Python source file.

    Stores information required by the tracer to identify conditional
    branches, return statements, and function-level global declarations.
    """

    def __init__(self):
        self.branches: dict[int, dict] = {}
        self.global_declarations: dict[int, frozenset] = {}
        # self.return_lines: set[int] = set()


class _FileIndex:
    """Static AST index for Python source files.

    Each source file is parsed at most once. The resulting AST metadata is
    cached and reused by the tracer for branch detection, return-statement
    detection, and global-declaration lookup.
    """

    def __init__(self):
        self._cache: dict[str, _FileIndexData] = {}

    def for_file(self, filename: str) -> _FileIndexData:
        """Return cached AST metadata for a Python source file.

        If the file has not been indexed yet, it is parsed and its branch,
        return-statement, and global-declaration metadata are built before
        being stored in the cache.

        Args:
            filename: Path to the Python source file.

        Returns:
            The cached metadata for the file. If the file cannot be read
            or parsed, an empty ``_FileIndexData`` instance is returned
            and cached.
        """
        cached = self._cache.get(filename)

        if cached is not None:
            return cached

        result = _FileIndexData()

        try:
            with open(filename, "r", encoding="utf-8") as file:
                source = file.read()

            tree = ast.parse(source, filename)

        except (
            OSError,
            SyntaxError,
            UnicodeDecodeError,
        ):
            self._cache[filename] = result
            return result

        self._build_branches(tree, result)
        self._build_global_declarations(tree, result)
        # self._build_return_lines(tree, result)

        self._cache[filename] = result

        return result

    @staticmethod
    def _build_branches(
        tree: ast.AST,
        result: _FileIndexData,
    ) -> None:
        """Build source ranges for ``if``/``elif``/``else`` branches.

        The tracer uses these ranges to determine which branch execution
        entered without re-evaluating the original condition.
        """
        for node in ast.walk(tree):
            if not isinstance(node, ast.If) or not node.body:
                continue

            true_range = (
                node.body[0].lineno,
                max(_end_line(statement) for statement in node.body),
            )

            false_range = None

            # A chained elif is represented as an If inside orelse,
            # so don't treat it as the parent's else.
            if node.orelse and not (
                len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If)
            ):
                false_range = (
                    node.orelse[0].lineno,
                    max(_end_line(statement) for statement in node.orelse),
                )

            result.branches[node.lineno] = {
                "true": true_range,
                "false": false_range,
            }

    # @staticmethod
    # def _build_return_lines(
    #     tree: ast.AST,
    #     result: _FileIndexData,
    # ) -> None:
    #     """Record source lines containing ``return`` statements."""
    #     for node in ast.walk(tree):
    #         if isinstance(node, ast.Return):
    #             result.return_lines.add(node.lineno)

    @staticmethod
    def _build_global_declarations(
        tree: ast.AST,
        result: _FileIndexData,
    ) -> None:
        """Index function-level ``global`` declarations.

        Nested functions, classes, lambdas, and their declarations are kept
        in their own scopes and are not included in the parent function's
        declaration set.
        """

        def collect(node, names):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.Global):
                    names.update(child.names)

                elif isinstance(
                    child,
                    (
                        ast.FunctionDef,
                        ast.AsyncFunctionDef,
                        ast.ClassDef,
                        ast.Lambda,
                    ),
                ):
                    # Don't leak nested scopes' global declarations.
                    continue

                else:
                    collect(child, names)

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = set()
                collect(node, names)

                if names:
                    first_lineno = (
                        node.decorator_list[0].lineno
                        if node.decorator_list
                        else node.lineno
                    )

                    result.global_declarations[first_lineno] = frozenset(names)


def _in_range(lineno: int, rng) -> bool:
    """Return whether a source line falls within an inclusive range."""
    return rng is not None and rng[0] <= lineno <= rng[1]


class RequestTracer:
    """Trace Python application execution for the current request.

    Uses ``sys.settrace`` to capture function calls, source-line execution,
    local and global state changes, branch outcomes, return values, and
    exceptions.

    Source metadata required by the tracer is obtained from a cached
    ``_FileIndex``. This includes branch ranges, return statement lines,
    and function-level global declarations.

    Captured values and source assignments are passed through the
    redaction layer before being added to the request buffer. This
    prevents values associated with sensitive names such as passwords,
    tokens, API keys, and credentials from being stored in the trace.

    Tracing is installed process-wide (see ``enable()``) and restricted to
    the configured application roots. It can be limited by disabling line
    or branch capture and by setting a maximum event count.
    """

    def __init__(
        self,
        trace_roots: list[str],
        capture_lines: bool = True,
        capture_branches: bool = True,
        diff_locals: bool = True,
        max_events: int = 5000,
    ):
        """Initialize the request tracer.

        Args:
            trace_roots: Directories containing application source files that
                should be traced.
            capture_lines: Whether to record source-line execution events.
            capture_branches: Whether to record ``if``/``elif``/``else``
                branch outcomes.
            diff_locals: Whether to record only local/global values that
                changed since the previous traced line.
            max_events: Maximum number of events stored for a request before
                tracing is marked as truncated.
        """
        self.trace_roots = [os.path.abspath(path) for path in trace_roots]
        self.capture_lines = capture_lines
        self.capture_branches = capture_branches
        self.diff_locals = diff_locals
        self.max_events = max_events

        # self._thread_state = threading.local()
        self._installed = False
        self._install_lock = threading.Lock()

        self._file_index = _FileIndex()

        self._pending_branch: dict[int, int] = {}
        # frame id -> last emitted {"local:x": repr, "global:A": repr, ...}
        self._last_snapshot: dict[int, dict] = {}

    def enable(self):
        """Install this tracer, process-wide, once.

        ``sys.settrace`` is fundamentally per-thread -- there's no way to
        reach a thread from outside it. The previous version of this method
        reference-counted ``sys.settrace`` on/off on whatever thread called
        it, which is correct for the event-loop thread handling async
        routes, but never reaches the separate worker threads FastAPI/
        Starlette dispatch sync ``def`` route bodies onto (via AnyIO's
        ``to_thread.run_sync``) -- ``sys.settrace`` was simply never turned
        on there.

        ``threading.settrace()`` fixes that: it installs the trace function
        on every thread the process creates from this point forward,
        including those worker threads. This needs to happen before a
        worker thread is created, not per-request after the fact, which is
        why this is now a one-time install rather than a per-request
        toggle -- calling it again is a cheap no-op.

        The ``_trace`` callback itself remains the real per-request gate:
        it already bails out immediately via ``current_buffer.get() is
        None`` whenever nothing is actively being traced on that thread at
        that moment (contextvars propagate correctly into AnyIO worker
        threads, so this still resolves correctly even though
        ``sys.settrace`` itself has no concept of "this specific request").
        """
        if self._installed:
            return

        with self._install_lock:
            if self._installed:
                return

            self._installed = True
            sys.settrace(self._trace)
            threading.settrace(self._trace)

    def disable(self):
        """No-op, kept only so existing enable()/disable() call sites (e.g.
        the ASGI middleware's per-request pair) don't need to change.

        Actually turning ``sys.settrace`` off per-request is no longer
        correct: worker threads are pooled and reused across many
        requests, so disabling tracing after one request would silently
        stop tracing every future request that happens to land on the same
        thread. Tracing now stays installed for the life of the process --
        ``current_buffer`` being unset between requests is what actually
        stops events from being recorded, not this.
        """
        return

    def _in_scope(self, filename: str) -> bool:
        """Return whether a source file should be traced.

        Files outside the configured trace roots, pseudo-files, and the
        tracer's own source file are excluded.
        """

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
        """Clear cached tracing state associated with a stack frame."""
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

        file_index = self._file_index.for_file(frame.f_code.co_filename)

        info = file_index.branches.get(test_lineno)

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
        """Capture source and changed local/global values for a traced line.

        When ``diff_locals`` is enabled, only values whose represented
        values differ from the previous snapshot of the frame are returned.
        """
        file_index = self._file_index.for_file(frame.f_code.co_filename)

        declared = file_index.global_declarations.get(
            frame.f_code.co_firstlineno,
            frozenset(),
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
        """Process a Python tracing event and append it to the request buffer.

        Handles function calls, source-line execution, returns, and
        exceptions. Values captured by the tracer are passed through the
        redaction layer before being stored.

        Args:
            frame: Current Python execution frame.
            event: Trace event type such as ``call``, ``line``, ``return``,
                or ``exception``.
            arg: Event-specific value supplied by ``sys.settrace``.

        Returns:
            The trace callback for continued tracing, or ``None`` when
            tracing should stop for the current frame.
        """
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
            # Resolve previous branch.
            if self.capture_branches:
                self._resolve_pending_branch(frame, buf, ts_ms)

                file_index = self._file_index.for_file(code.co_filename)

                if frame.f_lineno in file_index.branches:
                    self._pending_branch[id(frame)] = frame.f_lineno

            # Return statements are represented by the return event,
            # which contains the evaluated return value.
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
