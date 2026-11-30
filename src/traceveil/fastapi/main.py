from __future__ import annotations

from collections.abc import Callable, Sequence

from fastapi import APIRouter, FastAPI, Request
from fastapi.params import Depends
from fastapi.responses import HTMLResponse
from starlette.types import Scope

from traceveil.core import IgnoredPath, TraceveilCore
from traceveil.fastapi.middleware import ASGITracingMiddleware
from traceveil.fastapi.traces_api import TraceveilAPI
from traceveil.store import TraceStore

__all__ = ["FastAPITraceveil", "IgnoredPath"]


class FastAPITraceveil(TraceveilCore):
    """FastAPI integration for Traceveil request tracing.

    Provides a dashboard/API router, a tracing middleware, and ``init_app``
    as a one-call setup. Use the building blocks for finer control.
    """

    def __init__(
        self,
        store: TraceStore,
        *,
        trace_roots: Sequence[str],
        prefix: str = "/traceveil",
        ignore_paths: list[IgnoredPath] | None = None,
        capture_lines: bool = True,
        capture_globals: bool = False,
        sample: Callable[[Scope], bool] = lambda _: True,
        max_events: int = 5000,
        add_trace_id_header: bool = False,
    ) -> None:
        """
        Args:
            store: TraceStore used to persist captured traces.
            trace_roots: Filesystem roots of the application code to trace.
            prefix: URL prefix where the dashboard and API are served.
            ignore_paths: Exact paths (and methods) that should not be traced.
            capture_lines: Capture line-level execution events.
            capture_globals: Capture globals used by traced functions.
                May record sensitive data.
            sample: Callback deciding whether a request is traced.
            max_events: Maximum events recorded per request.
            add_trace_id_header: Add an ``x-trace-id`` header to traced responses.
        """

        super().__init__(
            store,
            trace_roots=trace_roots,
            prefix=prefix,
            ignore_paths=ignore_paths,
            capture_lines=capture_lines,
            capture_globals=capture_globals,
            max_events=max_events,
            add_trace_id_header=add_trace_id_header,
        )
        self.sample = sample

    # Building blocks
    def create_router(
        self,
        *,
        dependencies: Sequence[Depends] | None = None,
        include_in_schema: bool = False,
    ) -> APIRouter:
        """Build the router serving the dashboard and API.

        Must be mounted at ``self.prefix``, since the dashboard and the
        reserved-path check depend on it.

        Args:
            dependencies: Dependencies applied to every route (e.g. auth).
                Traces can contain sensitive data, so protect them.
            include_in_schema: Show the routes in the OpenAPI docs.
        """

        router = APIRouter(
            dependencies=dependencies or [],
            include_in_schema=include_in_schema,
            tags=["Traceveil services"],
        )
        router.add_api_route(
            "",
            self._dashboard,
            methods=["GET"],
            response_class=HTMLResponse,
            summary="Open the Traceveil dashboard",
            description=(
                "Serve the Traceveil web dashboard for browsing and inspecting "
                "captured request traces."
            ),
        )

        router.include_router(TraceveilAPI(store=self.store).router, prefix="/api")

        return router

    async def _dashboard(self, request: Request) -> HTMLResponse:
        return HTMLResponse(
            content=self._load_dashboard_html(
                api_base_url=self.api_base_url, app_name=request.app.title
            )
        )

    def add_middleware(self, app: FastAPI) -> None:
        """Add the tracing middleware to ``app``.

        Raises:
            RuntimeError: If the middleware was already added to this app.
        """

        if app in self._middleware_apps:
            raise RuntimeError("Traceveil middleware is already added to this app.")

        def sample_excluding_self(scope: Scope) -> bool:
            if self.should_skip(scope.get("path", ""), scope.get("method", "")):
                return False

            return self.sample(scope)

        app.add_middleware(
            ASGITracingMiddleware,
            tracer=self.tracer,
            store=self.store,
            sample=sample_excluding_self,
            add_trace_id_header=self.add_trace_id_header,
        )

        self._middleware_apps.add(app)  # only after success

    def init_app(
        self,
        app: FastAPI,
        *,
        enabled: bool = False,
        dependencies: Sequence[Depends] | None = None,
    ) -> None:
        """Mount the router at ``self.prefix`` and add the tracing middleware.

        Args:
            app: FastAPI application to instrument.
            enabled: If False, do nothing (e.g. disable in production).
            dependencies: Dependencies applied to the traceveil dashboard and API routes.

        Raises:
            RuntimeError: if already initialized on this app.
        """

        if not enabled:
            return

        # Fail before modifying the app, so a failed call leaves no routes behind.
        if app in self._middleware_apps:
            raise RuntimeError("Traceveil middleware is already added to this app.")

        if app in self._initialized_apps:
            raise RuntimeError("Traceveil is already initialized on this app.")

        app.include_router(
            self.create_router(dependencies=dependencies),
            prefix=self.prefix,
        )
        self.add_middleware(app)

        self._initialized_apps.add(app)

        self._print_installation_info()  # only after everything succeeded
