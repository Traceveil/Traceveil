from __future__ import annotations

import re
import weakref
from collections.abc import Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import make_url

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


class TraceveilCore:
    """Framework-independent part of a Traceveil integration.

    Holds the store, the tracer, the reserved URL prefix and the ignore rules.
    Framework integrations (FastAPI, Flask) subclass it and add their own
    router, middleware and ``init_app``.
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
        max_events: int = 5000,
        add_trace_id_header: bool = False,
    ) -> None:
        self.store = store
        self.prefix = "/" + prefix.strip("/")

        if self.prefix == "/":
            raise ValueError("prefix must not be the root path")

        # Apps this instance has been attached to (weak, so tests don't leak apps).
        self._initialized_apps: weakref.WeakSet[Any] = weakref.WeakSet()
        self._middleware_apps: weakref.WeakSet[Any] = weakref.WeakSet()

        self.tracer = RequestTracer(
            trace_roots,
            capture_lines=capture_lines,
            capture_globals=capture_globals,
            max_events=max_events,
        )
        self.add_trace_id_header = add_trace_id_header
        self._reserved = re.compile(rf"^{re.escape(self.prefix)}(?:/.*)?$")

        self.ignore_paths: dict[str, set[VALID_METHODS]] = {}
        for rule in ignore_paths or []:
            if rule.path is None:
                continue

            self.ignore_paths.setdefault(rule.path, set()).update(rule.methods)

        self.api_base_url = f"{self.prefix}/api"

    def bypass_traceveil(self, path: str) -> bool:
        """Return True if ``path`` belongs to Traceveil (``prefix``).

        Use it in your own global middleware (rate limiting, auth, logging)
        to skip Traceveil routes.

        See example at: https://github.com/Traceveil/Traceveil/blob/main/examples/app/middlewares.py
        """

        return bool(self._reserved.match(path))

    def should_skip(self, path: str, method: str) -> bool:
        """Return True if a request must never be traced.

        That is the case for Traceveil's own routes and for paths and methods
        listed in ``ignore_paths``.
        """

        # Never trace Traceveil's own dashboard and API routes.
        if self.bypass_traceveil(path):
            return True

        # Skip paths the user excluded with ignore_paths (exact match only; no strip).
        ignored_methods = self.ignore_paths.get(path)

        return bool(ignored_methods) and (
            "*" in ignored_methods or method.upper() in ignored_methods  # type: ignore[operator]
        )

    def _load_dashboard_html(
        self, api_base_url: str, app_name: str | None = None
    ) -> str:
        """Load and prepare the Traceveil dashboard HTML."""
        html_path = Path(__file__).resolve().parent / "ui" / "index.html"

        html = html_path.read_text(encoding="utf-8")
        title = f"{app_name} - Dashboard" if app_name else "Dashboard"

        html = html.replace("{{APP_NAME}}", title)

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
