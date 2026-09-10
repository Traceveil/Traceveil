from __future__ import annotations

import ast
import linecache
import site
import sys
import threading
import time
import types
from collections.abc import Sequence
from pathlib import Path

from traceveil.context import current_buffer
from traceveil.crypto import (
    _REDACTED,
    _redact_value,
    is_sensitive_name,
    redact_repr,
)

_TRACEVEIL_ROOT = Path(__file__).resolve().parent


def _get_excluded_roots() -> set[Path]:
    """Return a set of paths that should be excluded from tracing."""

    roots = {
        Path(sys.prefix).resolve(),
        Path(sys.base_prefix).resolve(),
        _TRACEVEIL_ROOT,  # Exclude the traceveil package itself from tracing
    }

    if hasattr(site, "getsitepackages"):
        roots.update(Path(path).resolve() for path in site.getsitepackages())

    user_site = site.getusersitepackages()
    if user_site:
        roots.add(Path(user_site).resolve())

    return roots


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

    Uses :mod:`sys.monitoring` (`PEP 669
    <https://peps.python.org/pep-0669/>`_, added in Python 3.12) to
    capture function calls, source-line execution, local and global
    state changes, branch outcomes, return values, and exceptions.

    ``sys.monitoring`` distinguishes a *genuine* function call/return
    from a coroutine or generator merely *suspending* and later
    *resuming* -- these are the separate ``PY_START``/``PY_RETURN`` and
    ``PY_RESUME``/``PY_YIELD`` events. This tracer only ever registers
    callbacks for ``PY_START``/``PY_RETURN``, so an ``async def``
    endpoint that awaits real I/O many times over still produces exactly
    one call event and one return event, not one pair per suspension.

    A related side effect: the implicit ``StopIteration`` CPython uses
    internally to end a generator/coroutine is routed by
    ``sys.monitoring`` to its own ``STOP_ITERATION`` event, which this
    tracer does not subscribe to. The old implementation, built on
    ``sys.settrace``'s ``"exception"`` event, could not make that
    distinction and would occasionally log a spurious ``StopIteration``
    exception for a coroutine that actually finished normally.

    Because ``sys.monitoring`` state belongs to the whole process rather
    than to a single thread, enabling this tracer instruments every
    thread at once -- including a worker thread a synchronous request
    handler runs in (e.g. via Starlette's ``run_in_threadpool``). No
    per-thread setup is required. Each event is still attributed to the
    correct request by reading ``current_buffer`` (a ``ContextVar``),
    which Starlette/anyio copy into that worker thread automatically.

    Source metadata required by the tracer is obtained from a cached
    ``_FileIndex``. This includes branch ranges, return statement lines,
    and function-level global declarations.

    Captured values and source assignments are passed through the
    redaction layer before being added to the request buffer. This
    prevents values associated with sensitive names such as passwords,
    tokens, API keys, and credentials from being stored in the trace.

    Tracing is restricted to the configured application roots. A code
    object outside those roots is identified the first time it runs and
    is then permanently excluded via ``sys.monitoring.DISABLE`` for that
    location, so steady-state overhead for third-party and stdlib code
    approaches zero rather than paying a scope-check on every event.
    """

    def __init__(
        self,
        trace_roots: Sequence[str],
        capture_lines: bool = True,
        capture_branches: bool = True,
        diff_locals: bool = True,
        max_events: int = 5000,
        tool_id: int = 3,
    ):
        """Initialize the request tracer.

        Args:
            trace_roots: Contains application source files that
                should be traced.
            capture_lines: Whether to record source-line execution events.
            capture_branches: Whether to record ``if``/``elif``/``else``
                branch outcomes.
            diff_locals: Whether to record only local/global values that
                changed since the previous traced line.
            max_events: Maximum number of events stored for a request before
                tracing is marked as truncated.
            tool_id: The ``sys.monitoring`` tool identifier (0-5) this
                tracer registers under. IDs ``0``, ``1``, ``2``, and ``5``
                are reserved by convention for a debugger, coverage tool,
                profiler, and optimizer respectively
                (``sys.monitoring.DEBUGGER_ID`` / ``COVERAGE_ID`` /
                ``PROFILER_ID`` / ``OPTIMIZER_ID``). IDs ``3`` and ``4``
                are unreserved; ``3`` is used by default to reduce the
                chance of colliding with a debugger, ``coverage.py``, or
                a profiler that happens to be attached at the same time
                (e.g. during local development or CI). Multiple tools
                with distinct IDs can monitor the same process
                simultaneously without conflict. If this ID is already
                taken, ``enable()`` will raise ``ValueError`` -- pass a
                free one instead.
        """

        self.trace_roots = tuple(Path(path).resolve() for path in trace_roots)
        self.capture_lines = capture_lines
        self.capture_branches = capture_branches
        self.diff_locals = diff_locals
        self.max_events = max_events

        self._tool_id = tool_id
        self._tool_name = "traceveil"

        self._file_index = _FileIndex()

        self._pending_branch: dict[int, int] = {}

        # frame id -> last emitted {"local:x": repr, "global:A": repr, ...}
        self._last_snapshot: dict[int, dict] = {}

        # Always exclude the active Python environment and installed packages.
        self._excluded_roots = _get_excluded_roots()

        # Cache whether each filename is inside the tracing scope.
        self._scope_cache: dict[str, bool] = {}

        # id(code) for code objects that have already had PY_RETURN/LINE
        # locally enabled, so _ensure_local_events() is a no-op afterwards.
        self._configured_code_ids: set[int] = set()

        # sys.monitoring state is process-wide, not per-thread, so the
        # enable/disable reference count is shared and lock-protected
        # rather than kept in threading.local() as it was previously.
        self._enable_lock = threading.Lock()
        self._enable_count = 0

    def enable(self):
        """Enable tracing for the whole process.

        Nested calls are reference-counted so tracing remains active
        until the matching number of ``disable()`` calls has been made.
        Because ``sys.monitoring`` has no per-thread concept, this
        reference count -- unlike the previous ``sys.settrace``-based
        implementation's ``threading.local()`` counter -- is shared and
        protected by a lock, so it is safe to call from any thread and
        from any number of concurrently running asyncio tasks. As a
        consequence, tracing is active process-wide for as long as at
        least one request is being traced anywhere, on any thread.
        """
        with self._enable_lock:
            if self._enable_count == 0:
                self._install_monitoring()

            self._enable_count += 1

    def disable(self):
        """Disable tracing for the whole process.

        Tracing is removed only when the corresponding enable/disable
        reference count reaches zero, i.e. once no request is being
        traced anywhere in the process.
        """
        with self._enable_lock:
            self._enable_count = max(self._enable_count - 1, 0)

            if self._enable_count == 0:
                self._uninstall_monitoring()

    def _install_monitoring(self) -> None:
        """Register this tracer's callbacks and activate its events.

        ``PY_START`` and ``RAISE`` are activated globally, since a call
        or a raised exception can happen in code we haven't seen before
        and thus haven't been able to locally enable events for yet.
        ``PY_RETURN`` and ``LINE`` are deliberately *not* activated
        globally -- they are turned on per code object, the first time
        each in-scope function is entered, via ``_ensure_local_events``.
        This is what keeps line-level tracing from adding overhead to
        code outside ``trace_roots``.

        ``PY_RESUME``/``PY_YIELD`` are never registered at all -- see
        the class docstring.
        """
        events = sys.monitoring.events

        sys.monitoring.use_tool_id(self._tool_id, self._tool_name)

        sys.monitoring.register_callback(
            self._tool_id, events.PY_START, self._on_py_start
        )
        sys.monitoring.register_callback(
            self._tool_id, events.PY_RETURN, self._on_py_return
        )
        sys.monitoring.register_callback(self._tool_id, events.LINE, self._on_line)
        sys.monitoring.register_callback(self._tool_id, events.RAISE, self._on_raise)

        sys.monitoring.set_events(self._tool_id, events.PY_START | events.RAISE)

    def _uninstall_monitoring(self) -> None:
        """Unregister this tracer from ``sys.monitoring``.

        ``clear_tool_id`` tears down every event -- global and
        per-code-object -- and every callback registered under this
        tool id in one call. ``free_tool_id`` then releases the id so
        another tool may claim it. The next ``enable()`` call starts
        from a clean slate.
        """
        sys.monitoring.clear_tool_id(self._tool_id)
        sys.monitoring.free_tool_id(self._tool_id)
        self._configured_code_ids.clear()

    def _in_scope(self, filename: str) -> bool:
        """Return whether a source file is inside the configured application roots.

        Results are cached by filename because this method is called for every
        traced event. This avoids repeatedly resolving paths and checking
        relative paths for the same source file.
        """
        cached = self._scope_cache.get(filename)

        if cached is not None:
            return cached

        # Don't trace pseudo files.
        if not filename or filename.startswith("<"):
            self._scope_cache[filename] = False
            return False

        path = Path(filename).resolve()

        # Never trace Python environment / installed packages.
        if any(path.is_relative_to(root) for root in self._excluded_roots):
            self._scope_cache[filename] = False
            return False

        # Only trace files inside configured application roots.
        result = any(path.is_relative_to(root) for root in self.trace_roots)

        self._scope_cache[filename] = result
        return result

    def _ensure_local_events(self, code) -> None:
        """Turn on ``PY_RETURN``/``LINE`` for a single in-scope code object.

        Called from ``_on_py_start`` the first time each in-scope
        function is entered; a no-op on every subsequent call for that
        same code object. Per ``sys.monitoring`` semantics, local events
        add to whatever is enabled globally without needing to be (and
        without being) turned on globally themselves, which is what
        keeps these two events scoped to application code only.
        """
        code_id = id(code)

        if code_id in self._configured_code_ids:
            return

        self._configured_code_ids.add(code_id)

        events = sys.monitoring.events
        local_events = events.PY_RETURN

        if self.capture_lines or self.capture_branches:
            local_events |= events.LINE

        sys.monitoring.set_local_events(self._tool_id, code, local_events)

    def _clear_frame_state(self, frame) -> None:
        """Clear cached tracing state associated with a stack frame."""
        fid = id(frame)
        self._pending_branch.pop(fid, None)
        self._last_snapshot.pop(fid, None)

    def _active_buffer(self):
        """Return the current request's buffer, or ``None`` if this event
        should not be recorded.

        Returns ``None`` when there is no request currently being
        traced, the buffer has already been marked truncated, or the
        event cap has just been reached -- these are all per-request
        conditions and must never cause a ``sys.monitoring.DISABLE`` to
        be returned from a callback, since ``DISABLE`` is permanent and
        process-wide and would incorrectly silence this code location
        for every future request too.
        """
        buf = current_buffer.get()

        if buf is None or buf.truncated:
            return None

        if len(buf.events) >= self.max_events:
            buf.truncated = True
            return None

        return buf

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

    def _on_py_start(self, code, instruction_offset: int):
        """Handle a ``PY_START`` event: genuine entry into a Python function.

        Fires exactly once per real call. Unlike ``sys.settrace``'s
        ``"call"`` event, this never fires again for the same call when
        a coroutine or generator merely resumes after suspending on an
        ``await`` or ``yield`` -- that's ``PY_RESUME``, an event this
        tracer never subscribes to.

        For a code object outside ``trace_roots``, returns
        ``sys.monitoring.DISABLE`` so this exact call site is never
        visited again -- safe because scope is a static property of the
        file, not of any particular request.
        """
        if not self._in_scope(code.co_filename):
            return sys.monitoring.DISABLE

        self._ensure_local_events(code)

        buf = self._active_buffer()
        if buf is None:
            return None

        frame = sys._getframe(1)
        self._clear_frame_state(frame)  # defend against frame-id reuse

        ts_ms = (time.perf_counter() - buf.start_perf) * 1000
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
        return None

    def _on_py_return(self, code, instruction_offset: int, retval):
        """Handle a ``PY_RETURN`` event: genuine exit from a Python function.

        Fires exactly once per real return -- including the implicit
        return at the end of a generator or coroutine that finishes
        normally -- and never for a mid-function suspend (that's
        ``PY_YIELD``, an event this tracer never subscribes to).
        """
        buf = self._active_buffer()
        if buf is None:
            return

        frame = sys._getframe(1)
        self._clear_frame_state(frame)

        ts_ms = (time.perf_counter() - buf.start_perf) * 1000
        buf.seq += 1
        buf.events.append({
            "seq": buf.seq,
            "type": "return",
            "func": code.co_name,
            "file": code.co_filename,
            "line": frame.f_lineno,
            "ts_ms": ts_ms,
            "data": {"return_value": _safe_repr(retval)},
        })
        return

    def _on_line(self, code, line_number: int):
        """Handle a ``LINE`` event: a new source line is about to execute.

        Only fires for code objects that ``_ensure_local_events`` has
        enabled it for, i.e. in-scope code that has already been entered
        at least once.
        """
        buf = self._active_buffer()
        if buf is None:
            return

        frame = sys._getframe(1)
        ts_ms = (time.perf_counter() - buf.start_perf) * 1000

        if self.capture_branches:
            self._resolve_pending_branch(frame, buf, ts_ms)

            file_index = self._file_index.for_file(code.co_filename)
            if line_number in file_index.branches:
                self._pending_branch[id(frame)] = line_number

        if self.capture_lines:
            buf.seq += 1
            buf.events.append({
                "seq": buf.seq,
                "type": "line",
                "func": code.co_name,
                "file": code.co_filename,
                "line": line_number,
                "ts_ms": ts_ms,
                "data": self._capture_line_data(frame),
            })
        return

    def _on_raise(self, code, instruction_offset: int, exception: BaseException):
        """Handle a ``RAISE`` event: an exception was raised in traced code.

        ``RAISE`` is a global (not per-code-object) event, so this
        checks scope on every occurrence and must never return
        ``sys.monitoring.DISABLE`` -- ``RAISE`` cannot be individually
        disabled per location.

        ``sys.monitoring`` routes the implicit ``StopIteration`` used
        internally to end a generator or coroutine to a separate
        ``STOP_ITERATION`` event that this tracer does not subscribe
        to, so -- unlike the old ``sys.settrace``-based ``"exception"``
        event -- this never logs a spurious ``StopIteration`` for an
        async function that simply finished normally.
        """
        if not self._in_scope(code.co_filename):
            return

        buf = self._active_buffer()
        if buf is None:
            return

        frame = sys._getframe(1)
        self._clear_frame_state(frame)

        ts_ms = (time.perf_counter() - buf.start_perf) * 1000
        buf.seq += 1
        buf.events.append({
            "seq": buf.seq,
            "type": "exception",
            "func": code.co_name,
            "file": code.co_filename,
            "line": frame.f_lineno,
            "ts_ms": ts_ms,
            "data": {
                "exc_type": type(exception).__name__,
                "exc_value": _safe_repr(exception),
            },
        })
        return
