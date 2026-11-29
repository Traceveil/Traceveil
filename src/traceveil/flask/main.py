from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from flask import Blueprint, Flask, Response, current_app
from flask.signals import got_request_exception
from werkzeug.wsgi import get_path_info

from traceveil.core import IgnoredPath, TraceveilCore
from traceveil.flask.middleware import (
    WSGITracingMiddleware,
    record_unhandled_exception,
)
from traceveil.flask.traces_api import register_trace_routes
from traceveil.store import TraceStore

__all__ = ["FlaskTraceveil", "IgnoredPath"]


class FlaskTraceveil(TraceveilCore):
    """Flask integration for Traceveil request tracing.

    Provides a dashboard/API blueprint, a tracing WSGI middleware, and
    ``init_app`` as a one-call setup. Use the building blocks for finer control.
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
        sample: Callable[[dict[str, Any]], bool] = lambda _: True,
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
            sample: Callback deciding whether a request is traced. It receives
                the WSGI ``environ`` and returns True to trace the request.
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
    def create_blueprint(
        self,
        *,
        before_request: Sequence[Callable[[], Any]] | None = None,
    ) -> Blueprint:
        """Build the blueprint serving the dashboard and API.

        Must be registered with ``url_prefix=self.prefix``, since the dashboard
        and the reserved-path check depend on it.

        Args:
            before_request: Functions run before every Traceveil route, for
                example to require authentication. Each one takes no arguments
                and returns ``None`` to allow the request, or a response (or
                calls ``abort``) to stop it. Traces can contain sensitive data,
                so protect them.
        """

        bp = Blueprint("traceveil", __name__)

        for check in before_request or []:
            bp.before_request(check)

        bp.add_url_rule(
            "", "dashboard", self._dashboard, methods=["GET"], strict_slashes=False
        )
        register_trace_routes(bp, self.store)

        return bp

    def _dashboard(self) -> Response:
        return Response(
            self._load_dashboard_html(
                api_base_url=self.api_base_url, app_name=current_app.name
            ),
            mimetype="text/html",
        )

    def add_middleware(self, app: Flask) -> None:
        """Wrap ``app.wsgi_app`` with the tracing middleware.

        Raises:
            RuntimeError: If the middleware was already added to this app.
        """

        if app in self._middleware_apps:
            raise RuntimeError("Traceveil middleware is already added to this app.")

        def sample_excluding_self(environ: dict[str, Any]) -> bool:
            path = get_path_info(environ)
            method = environ.get("REQUEST_METHOD", "")

            if self.should_skip(path, method):
                return False

            return self.sample(environ)

        app.wsgi_app = WSGITracingMiddleware(  # type: ignore[method-assign]
            app.wsgi_app,
            tracer=self.tracer,
            store=self.store,
            sample=sample_excluding_self,
            add_trace_id_header=self.add_trace_id_header,
        )

        # Flask turns unhandled exceptions into 500 responses before they reach
        # the middleware, so record them from the signal.
        got_request_exception.connect(record_unhandled_exception, app, weak=False)

        self._middleware_apps.add(app)  # only after success

    def init_app(
        self,
        app: Flask,
        *,
        enabled: bool = False,
        before_request: Sequence[Callable[[], Any]] | None = None,
    ) -> None:
        """Register the blueprint at ``self.prefix`` and add the tracing middleware.

        Args:
            app: Flask application to instrument.
            enabled: If False, do nothing (e.g. disable in production).
            before_request: Functions run before every Traceveil route, for
                example to require authentication.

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

        app.register_blueprint(
            self.create_blueprint(before_request=before_request),
            url_prefix=self.prefix,
        )
        self.add_middleware(app)

        self._initialized_apps.add(app)

        self._print_installation_info()  # only after everything succeeded
