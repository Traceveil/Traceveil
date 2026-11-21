from __future__ import annotations

import re
import weakref
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from fastapi import APIRouter, FastAPI
from fastapi.params import Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import make_url
from starlette.types import Scope

from traceveil.fastapi.middleware import ASGITracingMiddleware
from traceveil.fastapi.traces_api import TraceveilAPI
from traceveil.store import TraceStore
from traceveil.tracer import RequestTracer

VALID_METHODS = Literal["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "*"]


class IgnoredPath(BaseModel):
    path: str | None = Field(
        default=None, description="The path to ignore for tracing."
    )
    methods: set[VALID_METHODS] = Field(
        default={"*"},
        description="HTTP methods to ignore. '*' matches all methods.",
    )


class FastAPITraceveil:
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

        self.store = store
        self.prefix = "/" + prefix.strip("/")

        if self.prefix == "/":
            raise ValueError("prefix must not be the root path")

        self._initialized_apps: weakref.WeakSet[FastAPI] = weakref.WeakSet()
        self._middleware_apps: weakref.WeakSet[FastAPI] = weakref.WeakSet()

        self.tracer = RequestTracer(
            trace_roots,
            capture_lines=capture_lines,
            capture_globals=capture_globals,
            max_events=max_events,
        )
        self.sample = sample
        self.add_trace_id_header = add_trace_id_header
        self._reserved = re.compile(rf"^{re.escape(self.prefix)}(?:/.*)?$")

        self.ignore_paths: dict[str, set[VALID_METHODS]] = {}
        for rule in ignore_paths or []:
            if rule.path is None:
                continue

            self.ignore_paths.setdefault(rule.path, set()).update(rule.methods)

        self.api_base_url = f"{self.prefix}/api"
        self._dashboard_html = self._load_dashboard_html(api_base_url=self.api_base_url)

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

    async def _dashboard(self) -> HTMLResponse:
        return HTMLResponse(content=self._dashboard_html)

    def add_middleware(self, app: FastAPI) -> None:
        """Add the tracing middleware to ``app``.

        Raises:
            RuntimeError: If the middleware was already added to this app.
        """

        if app in self._middleware_apps:
            raise RuntimeError("Traceveil middleware is already added to this app.")

        def sample_excluding_self(scope: Scope) -> bool:
            path = scope.get("path", "").strip()
            method = scope.get("method", "").upper().strip()

            if self.bypass_traceveil(path):
                return False

            ignored_methods = self.ignore_paths.get(path, None)

            if ignored_methods and (
                "*" in ignored_methods or method in ignored_methods
            ):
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

    def bypass_traceveil(self, path: str) -> bool:
        """Return True if ``path`` belongs to Traceveil (``prefix``).

        Use it in your own global middleware (rate limiting, auth, logging)
        to skip Traceveil routes.

        See example at: https://github.com/Traceveil/Traceveil/blob/main/examples/middlewares.py
        """

        return bool(self._reserved.match(path))

    def _load_dashboard_html(self, api_base_url: str) -> str:
        """Load and prepare the Traceveil dashboard HTML."""
        project_root = Path(__file__).resolve().parents[1]
        html_path = project_root / "ui" / "index.html"

        html = html_path.read_text(encoding="utf-8")

        return html.replace("{{API_BASE_URL}}", api_base_url)

    @staticmethod
    def _sqlite_gitignore_path(db_url: str) -> str | None:
        """Return the SQLite file path worth gitignoring, or None."""
        try:
            url = make_url(db_url)
        except Exception:  # noqa: BLE001
            return None

        if url.get_backend_name() != "sqlite":
            return None

        database = url.database  # None or ":memory:" for in-memory databases
        if not database or database == ":memory:":
            return None

        # URI form: sqlite:///file:app.db?uri=true
        if database.startswith("file:"):
            database = database.removeprefix("file:").split("?", 1)[0]
            if not database or database.startswith(":memory:"):
                return None

        # Absolute paths usually live outside the repo, so .gitignore hint is useless
        if (
            PurePosixPath(database).is_absolute()
            or PureWindowsPath(database).is_absolute()
        ):
            return None

        return database

    def _print_installation_info(self) -> None:
        """Print Traceveil installation information."""

        sqlite_path = self._sqlite_gitignore_path(self.store.db_url)

        lines = [
            "\n",
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n",
            "\033[1;36m  🔍 Traceveil\033[0m\n",
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n",
            f"\033[1;32m  UI    \033[0m {self.prefix}\n",
            f"\033[1;33m  API   \033[0m {self.api_base_url}\n",
            f"\033[1;33m  Reserved Prefix \033[0m {self.prefix}/*\n",
            f"\033[1;31m  ⚠  Add to .gitignore: \033[0m {sqlite_path}\n"
            if sqlite_path
            else "",
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n",
        ]

        print("".join(lines))
