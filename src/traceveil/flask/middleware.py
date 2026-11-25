from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from flask import has_request_context, request
from werkzeug.wsgi import get_path_info

from traceveil.context import RequestBuffer, current_buffer
from traceveil.logger import logger
from traceveil.store import TraceStore
from traceveil.tracer import RequestTracer

#: ``environ`` key used to pass an unhandled exception from Flask to the middleware.
EXCEPTION_ENVIRON_KEY = "traceveil.exception"


def record_unhandled_exception(
    sender: Any, exception: BaseException, **extra: Any
) -> None:
    """Remember the exception of a request that Flask turned into a 500 response.

    Flask catches unhandled exceptions and returns a 500 response, so they do
    not reach the WSGI middleware. Connected to ``got_request_exception``.
    """
    if has_request_context():
        request.environ[EXCEPTION_ENVIRON_KEY] = (
            f"{exception.__class__.__name__}: {exception}"
        )


class WSGITracingMiddleware:
    """Capture and persist request-level execution traces for WSGI applications.

    The middleware stores a per-request :class:`RequestBuffer` in a context
    variable, enables the tracer while the application handles the request,
    and saves the trace when the application returns.

    Only the work done before the application returns is traced. The body of a
    streamed response is produced afterwards, so it is not part of the trace.

    Requests can be filtered with the ``sample`` callback, which receives the
    WSGI ``environ``. Non-sampled requests are passed straight to the
    application.
    """

    def __init__(
        self,
        app: Callable[..., Any],
        tracer: RequestTracer,
        store: TraceStore,
        add_trace_id_header: bool,
        sample: Callable[[dict[str, Any]], bool] = lambda _: True,
    ) -> None:
        self.app = app
        self.tracer = tracer
        self.store = store
        self.sample = sample
        self.add_trace_id_header = add_trace_id_header

    def _should_trace(self, environ: dict[str, Any]) -> bool:
        """Call the user's sample callback. A failing callback must not fail the request."""
        try:
            return bool(self.sample(environ))
        except Exception:  # noqa: BLE001
            logger.exception("Traceveil sample callback failed; request not traced")
            return False

    def __call__(
        self, environ: dict[str, Any], start_response: Callable[..., Any]
    ) -> Any:
        """Trace a request and persist its execution data."""
        if not self._should_trace(environ):
            return self.app(environ, start_response)

        request_id = str(uuid.uuid4())
        buf = RequestBuffer(request_id)
        token = current_buffer.set(buf)
        self.tracer.enable()

        status_holder: dict[str, int | None] = {"code": None}
        exc_repr: str | None = None
        started_wall = datetime.now().astimezone().isoformat()
        start_perf = time.perf_counter()

        def traced_start_response(status: str, headers: list, exc_info: Any = None):
            try:
                status_holder["code"] = int(status.split(" ", 1)[0])
            except ValueError:
                pass

            if self.add_trace_id_header:
                headers = [*headers, ("X-Trace-Id", request_id)]

            return start_response(status, headers, exc_info)

        try:
            return self.app(environ, traced_start_response)
        except Exception as e:
            exc_repr = f"{e.__class__.__name__}: {e}"

            if status_holder["code"] is None:
                # The server turns the escaped exception into a 500 response.
                status_holder["code"] = 500

            raise
        finally:
            self.tracer.disable()
            current_buffer.reset(token)

            if exc_repr is None:
                exc_repr = environ.get(EXCEPTION_ENVIRON_KEY)

            meta = {
                "id": request_id,
                "method": environ.get("REQUEST_METHOD", ""),
                "path": get_path_info(environ),
                "query_string": environ.get("QUERY_STRING", ""),
                "remote_addr": environ.get("REMOTE_ADDR"),
                "started_at": started_wall,
                "duration_ms": (time.perf_counter() - start_perf) * 1000,
                "status_code": status_holder["code"],
                "exception": exc_repr,
            }

            try:
                self.store.save(meta, buf)
            except Exception:  # noqa: BLE001
                logger.exception("Traceveil failed to save trace %s", request_id)
