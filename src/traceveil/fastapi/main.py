from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from traceveil.fastapi.middleware import ASGITracingMiddleware
from traceveil.fastapi.traces_api import TraceveilAPI
from traceveil.store import TraceStore
from traceveil.tracer import RequestTracer


class Traceveil:
    def __init__(
        self,
        app: FastAPI,
        store: TraceStore,
        *,
        ignore_paths: list[str] | None = None,
        trace_roots: list[str] | None = None,
        capture_lines: bool = True,
        sample: Callable[[dict], bool] = lambda scope: True,
        max_events: int = 5000,
    ):
        self.app = app
        self.store = store
        self.ignore_paths = set(ignore_paths or [])

        self.base_url = "/traceveil"
        self.api_base_url = f"{self.base_url}/api"

        self.tracer = RequestTracer(
            trace_roots or ["."],
            capture_lines=capture_lines,
            max_events=max_events,
        )

        self.reserved_path_pattern = re.compile(
            rf"^{re.escape(self.base_url)}(?:/.*)?$"
        )

        self.sample = sample

    def configure(self) -> Callable[[str], bool]:
        if not self.store.dev_mode:
            return lambda path: False

        self.endpoint_tag = "Traceveil services"

        self._register_dashboard()
        self._register_api()
        self._register_tracing_middleware()
        self._print_installation_info()

        return self.bypass_traceveil

    def _register_dashboard(self) -> None:
        dashboard_html = self._load_dashboard_html(
            api_base_url=self.api_base_url,
        )

        @self.app.get(
            self.base_url,
            tags=[self.endpoint_tag],
            summary="Open the Traceveil dashboard",
            description=(
                "Serve the Traceveil web dashboard for browsing and inspecting "
                "captured request traces."
            ),
        )
        async def trace_ui():
            return HTMLResponse(content=dashboard_html)

    def _register_api(self) -> None:

        self.app.include_router(
            TraceveilAPI(store=self.store).router,
            prefix=self.api_base_url,
            tags=[self.endpoint_tag],
        )

    def _register_tracing_middleware(self) -> None:

        def sample_excluding_self(scope) -> bool:
            path = scope.get("path", "")

            if path.startswith(self.base_url) or path in self.ignore_paths:
                return False

            return self.sample(scope)

        self.app.add_middleware(
            ASGITracingMiddleware,
            tracer=self.tracer,
            store=self.store,
            sample=sample_excluding_self,
        )

    def bypass_traceveil(self, path: str) -> bool:
        """Return whether ``path`` belongs to Traceveil."""
        return bool(self.reserved_path_pattern.match(path))

    def _load_dashboard_html(self, api_base_url: str) -> str:
        """Load and prepare the Traceveil dashboard HTML."""
        project_root = Path(__file__).resolve().parents[1]
        html_path = project_root / "ui" / "index.html"

        html = html_path.read_text(encoding="utf-8")

        return html.replace("{{API_BASE_URL}}", api_base_url)

    def _print_installation_info(self) -> None:
        """Print Traceveil installation information."""
        print(
            "\n"
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
            "\033[1;36m  🔍 Traceveil\033[0m\n"
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
            f"\033[1;32m  UI    \033[0m http://127.0.0.1:8000{self.base_url}\n"
            f"\033[1;33m  Reserved Prefix      \033[0m {self.api_base_url}/*\n"
            f"\033[1;31m  ⚠  Add to .gitignore: \033[0m {self.store.db_path}\n"
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
        )


def configure_traceveil(
    app: FastAPI,
    store: TraceStore,
    *,
    ignore_paths: list[str] | None = None,
    trace_roots: list[str] | None = None,
    capture_lines: bool = True,
    sample: Callable[[dict], bool] = lambda scope: True,
    max_events: int = 5000,
) -> Callable[[str], bool]:
    """Configure Traceveil tracing and its dashboard on a FastAPI application.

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
        >>> bypass_traceveil = configure_traceveil(app, store)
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
    return Traceveil(
        app,
        store,
        ignore_paths=ignore_paths,
        trace_roots=trace_roots,
        capture_lines=capture_lines,
        sample=sample,
        max_events=max_events,
    ).configure()
