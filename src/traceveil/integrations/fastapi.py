from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from traceveil.context import RequestBuffer, current_buffer
from traceveil.models import Request
from traceveil.store import TraceStore
from traceveil.tracer import RequestTracer


class ASGITracingMiddleware:
    """
    Capture and persist request-level execution traces using pure ASGI middleware.

    The middleware stores a per-request :class:`RequestBuffer` in a context
    variable so tracing data can be collected throughout the request lifecycle.

    Pure ASGI middleware is used instead of Starlette's ``BaseHTTPMiddleware``
    to avoid introducing an additional task boundary that can complicate
    context-variable propagation. Calling the downstream ASGI application
    directly keeps the request execution in the same task and ensures the
    request-specific tracing buffer remains available to coroutines executed
    during the request.

    Requests can be filtered using the ``sample`` callback. Non-sampled
    requests are passed directly to the downstream application without
    tracing.
    """

    def __init__(
        self,
        app: FastAPI,
        tracer: RequestTracer,
        store: TraceStore,
        sample: Callable[[dict], bool] = lambda scope: True,
    ):
        """
        Initialize the tracing middleware.

        Args:
            app: The downstream FastAPI application.
            tracer: Tracer responsible for collecting execution events.
            store: Trace store used to persist captured request traces.
            sample: Callback that determines whether a request should be
                traced. It receives the ASGI scope and should return ``True``
                to enable tracing for that request.
        """
        self.app = app
        self.tracer = tracer
        self.store = store
        self.sample = sample

    async def __call__(self, scope, receive, send):
        """Trace an HTTP request and persist its execution data."""
        if scope["type"] != "http" or not self.sample(scope):
            await self.app(scope, receive, send)
            return

        request_id = str(uuid.uuid4())
        buf = RequestBuffer(request_id)
        token = current_buffer.set(buf)
        self.tracer.enable()

        status_holder = {"code": None}
        exc_repr = None
        started_wall = datetime.now().astimezone().isoformat()

        start_perf = time.perf_counter()

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["code"] = message["status"]

                headers = list(message.get("headers", []))
                headers.append((b"x-trace-id", request_id.encode("ascii")))

                message = {**message, "headers": headers}

            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)

        except Exception as e:
            exc_repr = f"{e.__class__.__name__}: {e}"

            if status_holder["code"] is None:
                # ServerErrorMiddleware outside this middleware will convert
                # the exception into a 500 response, which does not pass
                # through our send_wrapper.
                status_holder["code"] = 500
            raise
        finally:
            self.tracer.disable()
            current_buffer.reset(token)

            client = scope.get("client")

            meta = {
                "id": request_id,
                "method": scope.get("method", ""),
                "path": scope.get("path", ""),
                "query_string": scope.get("query_string", b"").decode(
                    "utf-8",
                    "replace",
                ),
                "remote_addr": client[0] if client else None,
                "started_at": started_wall,
                "duration_ms": (time.perf_counter() - start_perf) * 1000,
                "status_code": status_holder["code"],
                "exception": exc_repr,
            }

            self.store.save(meta, buf)


def _load_dashboard_html(*, api_base_url: str) -> str:
    """Load and prepare the Traceveil dashboard HTML."""
    project_root = Path(__file__).resolve().parents[1]
    html_path = project_root / "ui" / "index.html"

    html = html_path.read_text(encoding="utf-8")

    return html.replace("{{API_BASE_URL}}", api_base_url)


def _print_installation_info(*, base_url: str, store: TraceStore) -> None:
    """Print Traceveil installation information."""
    print(
        "\n"
        "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
        "\033[1;36m  🔍 Traceveil\033[0m\n"
        "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
        f"\033[1;32m  UI    \033[0m http://127.0.0.1:8000{base_url}\n"
        f"\033[1;33m  Reserved Prefix      \033[0m {base_url}/*\n"
        f"\033[1;31m  ⚠  Add to .gitignore: \033[0m {store.db_path}\n"
        "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
    )


def install_fastapi(
    app: FastAPI,
    store: TraceStore,
    *,
    ignore_paths: list[str] | None = None,
    trace_roots: list[str] | None = None,
    capture_lines: bool = True,
    sample: Callable[[dict], bool] = lambda scope: True,
    max_events: int = 5000,
) -> Callable[[str], bool]:
    """Install Traceveil tracing and its dashboard on a FastAPI application.

    The Traceveil dashboard and API are exposed under the ``/traceveil``
    prefix. The returned callable can be passed to application middleware
    to bypass Traceveil-owned paths.

    Args:
        app: FastAPI application to instrument.
        store: TraceStore used to persist captured traces.
        ignore_paths: Additional paths that should not be traced.
        trace_roots: Filesystem roots containing application code to trace.
        capture_lines: Whether to capture line-level execution events.
        sample: Callback used to determine whether a request should be traced.
        max_events: Maximum number of events recorded per request.

    Returns:
        A callable that accepts a request path and returns ``True`` when
        the path belongs to Traceveil and should bypass application-level
        middleware.

    Example:
        >>> bypass_traceveil = install_fastapi(app, store)
        >>>
        >>> bypass_traceveil("/traceveil")
        True
        >>> bypass_traceveil("/traceveil/api")
        True
        >>> bypass_traceveil("/traceveil/api/123")
        True
        >>> bypass_traceveil("/users")
        False
    """

    if not store.dev_mode:
        return lambda path: False

    base_url = "/traceveil"
    api_base_url = f"{base_url}/api"

    ignored_paths = set(ignore_paths or [])
    reserved_path_pattern = re.compile(rf"^{re.escape(base_url)}(?:/.*)?$")

    tracer = RequestTracer(
        trace_roots or ["."],
        capture_lines=capture_lines,
        max_events=max_events,
    )

    # ---------------------------------------------------------
    # Traceveil dashboard
    # ---------------------------------------------------------
    dashboard_html = _load_dashboard_html(
        api_base_url=api_base_url,
    )

    @app.get(
        base_url,
        tags=["Traceveil services"],
        summary="Open the Traceveil dashboard",
        description=(
            "Serve the Traceveil web dashboard for browsing and inspecting "
            "captured request traces."
        ),
    )
    async def trace_ui():
        """Serve the Traceveil trace inspection dashboard."""
        return HTMLResponse(content=dashboard_html)

    # ---------------------------------------------------------
    # Traceveil API
    # ---------------------------------------------------------
    app.include_router(
        create_trace_router(
            store,
            path=api_base_url,
        )
    )

    # ---------------------------------------------------------
    # Trace request middleware
    # ---------------------------------------------------------
    user_sample = sample

    def sample_excluding_self(scope) -> bool:
        """Exclude Traceveil and user-defined paths from tracing."""
        path = scope.get("path", "")

        if path.startswith(base_url) or path in ignored_paths:
            return False

        return user_sample(scope)

    app.add_middleware(
        ASGITracingMiddleware,
        tracer=tracer,
        store=store,
        sample=sample_excluding_self,
    )

    # ---------------------------------------------------------
    # Traceveil middleware bypass matcher
    # ---------------------------------------------------------
    def bypass_traceveil(path: str) -> bool:
        """Return whether ``path`` belongs to Traceveil."""
        return bool(reserved_path_pattern.match(path))

    _print_installation_info(
        base_url=base_url,
        store=store,
    )

    return bypass_traceveil


def create_trace_router(store: TraceStore, path: str) -> APIRouter:
    """
    Create the Traceveil trace-management API router.

    Args:
        store: Trace store used to retrieve and delete traces.
        path: URL prefix under which trace endpoints are mounted.

    Returns:
        An :class:`APIRouter` containing endpoints for listing,
        inspecting, and deleting traces.
    """
    router = APIRouter(
        prefix=path,
        tags=["Traceveil services"],
    )

    @router.get(
        "",
        summary="List captured traces",
        description=(
            "Return captured request traces ordered by start time. "
            "Results can be limited and filtered by request ID, HTTP method, "
            "or request path."
        ),
    )
    def list_traces(limit: int = 100, q: str = ""):
        """Return a list of captured request traces."""

        limit = min(limit, 500)

        with Session(store.engine) as session:
            query = session.query(Request)

            if q:
                pattern = f"%{q}%"

                query = query.filter(
                    (Request.path.like(pattern))
                    | (Request.method.like(pattern))
                    | (Request.id.like(pattern))
                )

            requests = query.order_by(Request.started_at.desc()).limit(limit).all()

            return [
                {
                    "id": request.id,
                    "method": request.method,
                    "path": request.path,
                    "query_string": request.query_string,
                    "remote_addr": request.remote_addr,
                    "started_at": request.started_at,
                    "duration_ms": request.duration_ms,
                    "status_code": request.status_code,
                    "exception": request.exception,
                    "event_count": request.event_count,
                    "truncated": request.truncated,
                }
                for request in requests
            ]

    @router.delete(
        "",
        summary="Delete all traces",
        description="Delete all captured request traces from the Traceveil store.",
    )
    def delete_all_traces():
        """Delete all captured request traces."""
        count = store.delete_all()

        return {"deleted": True, "count": count}

    @router.get(
        "/{request_id}",
        summary="Get trace details",
        description=(
            "Return detailed information about a captured request, including "
            "its execution events."
        ),
    )
    def trace_detail(request_id: str):
        """Return detailed information for a captured request trace."""
        with Session(store.engine) as session:
            request = session.query(Request).filter(Request.id == request_id).first()

            if request is None:
                raise HTTPException(status_code=404, detail="Trace not found")

            events = [
                {
                    "seq": event.seq,
                    "type": event.type,
                    "func": event.func,
                    "file": event.file,
                    "line": event.line,
                    "ts_ms": event.ts_ms,
                    "data": event.data,
                }
                for event in request.events
            ]

            return {
                "request": {
                    "id": request.id,
                    "method": request.method,
                    "path": request.path,
                    "query_string": request.query_string,
                    "remote_addr": request.remote_addr,
                    "started_at": request.started_at,
                    "duration_ms": request.duration_ms,
                    "status_code": request.status_code,
                    "exception": request.exception,
                    "event_count": request.event_count,
                    "truncated": request.truncated,
                },
                "events": events,
            }

    @router.delete(
        "/{request_id}",
        summary="Delete a trace",
        description="Delete a single captured request trace by its ID.",
    )
    def delete_trace(request_id: str):
        """Delete a captured request trace by ID."""
        deleted = store.delete_trace(request_id)

        if not deleted:
            raise HTTPException(status_code=404, detail="Trace not found")

        return {"deleted": True, "request_id": request_id}

    return router
