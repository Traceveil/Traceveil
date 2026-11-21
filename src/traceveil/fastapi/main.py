from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from fastapi.params import Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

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


class Traceveil:
    def __init__(
        self,
        app: FastAPI,
        store: TraceStore,
        *,
        trace_roots: Sequence[str],
        ignore_paths: list[IgnoredPath] | None = None,
        enabled: bool = True,
        capture_lines: bool = True,
        capture_globals: bool = False,
        sample: Callable[[dict], bool] = lambda scope: True,
        max_events: int = 5000,
        dependencies: Sequence[Depends] | None = None,
        mount: bool = False,
        add_trace_id_header: bool = False,
    ):
        self.app = app
        self.store = store
        self.mount = mount
        self.endpoint_tag = "Traceveil services"

        self.ignore_paths: dict[str, set[VALID_METHODS]] = {}
        for rule in ignore_paths or []:
            if rule.path is None:
                continue

            self.ignore_paths.setdefault(rule.path, set()).update(rule.methods)

        self.dependencies = dependencies or []
        self.add_trace_id_header = add_trace_id_header

        self.base_url = "/traceveil"
        self.api_base_url = f"{self.base_url}/api"

        self.tracer = RequestTracer(
            trace_roots,
            capture_lines=capture_lines,
            capture_globals=capture_globals,
            max_events=max_events,
        )

        self.reserved_path_pattern = re.compile(
            rf"^{re.escape(self.base_url)}(?:/.*)?$"
        )

        self.sample = sample
        self.enabled = enabled

    def configure(self) -> Callable[[str], bool]:
        if not self.enabled:
            return lambda path: False

        if self.mount:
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
            dependencies=self.dependencies,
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
            dependencies=self.dependencies,
        )

    def _register_tracing_middleware(self) -> None:

        def sample_excluding_self(scope) -> bool:
            path = scope.get("path", "")
            method = scope.get("method", "").upper()

            if self.bypass_traceveil(path):
                return False

            ignored_methods = self.ignore_paths.get(path, None)

            if ignored_methods and (
                "*" in ignored_methods or method in ignored_methods
            ):
                return False

            return self.sample(scope)

        self.app.add_middleware(
            ASGITracingMiddleware,
            tracer=self.tracer,
            store=self.store,
            sample=sample_excluding_self,
            add_trace_id_header=self.add_trace_id_header,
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
        lines = [
            "\n",
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n",
            "\033[1;36m  🔍 Traceveil\033[0m\n",
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n",
        ]

        if not self.enabled:
            lines.append("\033[1;33m  Status \033[0m Disabled\n")
        else:
            lines.append("\033[1;32m  Status \033[0m Enabled\n")

            if self.mount:
                lines.extend([
                    f"\033[1;32m  UI    \033[0m {self.base_url}\n",
                    f"\033[1;33m  API   \033[0m {self.api_base_url}\n",
                ])
            else:
                lines.append("\033[1;33m  UI/API \033[0m Not mounted (mount=False)\n")

        lines.extend([
            f"\033[1;33m  Reserved Prefix \033[0m {self.base_url}/*\n",
            f"\033[1;31m  ⚠  Add to .gitignore: \033[0m {self.store.db_url.split('sqlite:///')[1]}\n"
            if self.store.db_url.startswith("sqlite:///")
            else "",
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n",
        ])

        print("".join(lines))


def configure_traceveil(
    app: FastAPI,
    store: TraceStore,
    *,
    enabled: bool = True,
    trace_roots: Sequence[str] = (".",),
    ignore_paths: list[IgnoredPath] | None = None,
    sample: Callable[[dict], bool] = lambda scope: True,
    capture_lines: bool = True,
    capture_globals: bool = False,
    max_events: int = 5000,
    dependencies: Sequence[Depends] | None = None,
    mount: bool = False,
    add_trace_id_header: bool = False,
) -> Callable[[str], bool]:
    """Configure Traceveil tracing and optionally mount its dashboard and API.

    Args:
        app: FastAPI application to instrument.
        store: TraceStore used to persist captured traces.
        enabled: Controls whether Traceveil is enabled for the FastAPI application.
        trace_roots: Filesystem roots containing application code to trace.
        ignore_paths: Additional paths that should not be traced.
        capture_lines: Whether to capture line-level execution events.
        capture_globals: Whether to capture global variables used by the traced function.
        sample: Callback used to determine whether a request should be traced.
        max_events: Maximum number of events recorded per request.
        dependencies: FastAPI dependencies applied to the Traceveil dashboard
            and API routes.
        mount: Whether to expose the Traceveil dashboard and API routes.
            Defaults to `False`.
        add_trace_id_header: Whether to add the ``x-trace-id`` response header
            to traced requests. Defaults to `False`.

    Returns:
        A callable that accepts a request path and returns ``True`` when
        the path belongs to Traceveil and should bypass application-level
        middleware.
    """
    return Traceveil(
        app,
        store,
        ignore_paths=ignore_paths,
        trace_roots=trace_roots,
        capture_lines=capture_lines,
        capture_globals=capture_globals,
        sample=sample,
        enabled=enabled,
        max_events=max_events,
        dependencies=dependencies,
        mount=mount,
        add_trace_id_header=add_trace_id_header,
    ).configure()
