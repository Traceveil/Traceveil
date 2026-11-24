from __future__ import annotations

import re
import weakref
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from flask import Blueprint, Flask, Response
from pydantic import BaseModel, Field
from sqlalchemy import make_url

from traceveil.flask.middleware import WSGITracingMiddleware
from traceveil.flask.traces_api import TraceveilAPI
from traceveil.store import TraceStore
from traceveil.tracer import RequestTracer

VALID_METHODS = Literal[
    "GET",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "OPTIONS",
    "HEAD",
    "*",
]


class IgnoredPath(BaseModel):
    path: str | None = Field(
        default=None,
        description="The path to ignore for tracing.",
    )
    methods: set[VALID_METHODS] = Field(
        default={"*"},
        description="HTTP methods to ignore. '*' matches all methods.",
    )


class FlaskTraceveil:
    """Flask integration for Traceveil request tracing."""

    def __init__(
        self,
        store: TraceStore,
        *,
        trace_roots: Sequence[str],
        prefix: str = "/traceveil",
        ignore_paths: list[IgnoredPath] | None = None,
        capture_lines: bool = True,
        capture_globals: bool = False,
        sample: Callable[[dict], bool] = lambda _: True,
        max_events: int = 5000,
        add_trace_id_header: bool = False,
    ) -> None:
        self.store = store
        self.prefix = "/" + prefix.strip("/")

        if self.prefix == "/":
            raise ValueError("prefix must not be the root path")

        self._initialized_apps: weakref.WeakSet[Flask] = weakref.WeakSet()
        self._middleware_apps: weakref.WeakSet[Flask] = weakref.WeakSet()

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

    def create_blueprint(
        self,
        *,
        url_prefix: str | None = None,
    ) -> Blueprint:
        """Create the Traceveil dashboard and API blueprint.

        Mount it at self.prefix.
        """

        blueprint = Blueprint(
            "traceveil",
            __name__,
            url_prefix=url_prefix or self.prefix,
        )

        @blueprint.get("/")
        @blueprint.get("")
        def dashboard():
            return Response(
                self._dashboard_html,
                mimetype="text/html",
            )

        api = TraceveilAPI(store=self.store)
        blueprint.register_blueprint(
            api.blueprint,
            url_prefix="/api",
        )

        return blueprint

    def add_middleware(self, app: Flask) -> None:
        """Install the WSGI tracing middleware."""

        if app in self._middleware_apps:
            raise RuntimeError("Traceveil middleware is already added to this app.")

        def sample_excluding_self(scope: dict) -> bool:
            path = scope.get("path", "").strip()
            method = scope.get("method", "").upper().strip()

            if self.bypass_traceveil(path):
                return False

            ignored_methods = self.ignore_paths.get(path)

            if ignored_methods and (
                "*" in ignored_methods or method in ignored_methods
            ):
                return False

            return self.sample(scope)

        app.wsgi_app = WSGITracingMiddleware(
            app.wsgi_app,
            tracer=self.tracer,
            store=self.store,
            sample=sample_excluding_self,
            add_trace_id_header=self.add_trace_id_header,
        )

        self._middleware_apps.add(app)

    def init_app(
        self,
        app: Flask,
        *,
        enabled: bool = False,
    ) -> None:
        """Register Traceveil dashboard, API, and middleware."""

        if not enabled:
            return

        if app in self._middleware_apps:
            raise RuntimeError("Traceveil middleware is already added to this app.")

        if app in self._initialized_apps:
            raise RuntimeError("Traceveil is already initialized on this app.")

        app.register_blueprint(self.create_blueprint())

        self.add_middleware(app)

        self._initialized_apps.add(app)

        self._print_installation_info()

    def bypass_traceveil(self, path: str) -> bool:
        """Check whether a path belongs to Traceveil."""

        return bool(self._reserved.match(path))

    @staticmethod
    def _load_dashboard_html(api_base_url: str) -> str:
        project_root = Path(__file__).resolve().parents[1]
        html_path = project_root / "ui" / "index.html"

        html = html_path.read_text(encoding="utf-8")

        return html.replace("{{API_BASE_URL}}", api_base_url)

    @staticmethod
    def _sqlite_gitignore_path(db_url: str) -> str | None:
        """Return the relative SQLite database path."""

        try:
            url = make_url(db_url)
        except Exception:  # noqa: BLE001
            return None

        if url.get_backend_name() != "sqlite":
            return None

        database = url.database

        if not database or database == ":memory:":
            return None

        if database.startswith("file:"):
            database = database.removeprefix("file:").split("?", 1)[0]

            if not database or database.startswith(":memory:"):
                return None

        if (
            PurePosixPath(database).is_absolute()
            or PureWindowsPath(database).is_absolute()
        ):
            return None

        return database

    def _print_installation_info(self) -> None:
        sqlite_path = self._sqlite_gitignore_path(self.store.db_url)

        lines = [
            "\n",
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n",
            "\033[1;36m  🔍 Traceveil (Flask)\033[0m\n",
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n",
            f"\033[1;32m  UI    \033[0m {self.prefix}\n",
            f"\033[1;33m  API   \033[0m {self.api_base_url}\n",
            f"\033[1;33m  Reserved Prefix \033[0m {self.prefix}/*\n",
            (
                f"\033[1;31m  ⚠ Add to .gitignore: \033[0m {sqlite_path}\n"
                if sqlite_path
                else ""
            ),
            "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n",
        ]

        print("".join(lines))
