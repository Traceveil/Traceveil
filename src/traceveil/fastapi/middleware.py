from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import datetime

from fastapi.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Receive, Scope, Send

from traceveil.context import RequestBuffer, current_buffer
from traceveil.logger import logger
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
        app: ASGIApp,
        tracer: RequestTracer,
        store: TraceStore,
        add_trace_id_header: bool,
        sample: Callable[[Scope], bool] = lambda _: True,
    ):
        """
        Initialize the tracing middleware.

        Args:
            app: The downstream FastAPI application.
            tracer: Tracer responsible for collecting execution events.
            store: Trace store used to persist captured request traces.
            add_trace_id_header: If True, the middleware will add an "X-Trace-Id" header to the response.
            sample: Callback that determines whether a request should be
                traced. It receives the ASGI scope and should return ``True``
                to enable tracing for that request.
        """
        self.app = app
        self.tracer = tracer
        self.store = store
        self.sample = sample
        self.add_trace_id_header = add_trace_id_header

    def _should_trace(self, scope: Scope) -> bool:
        """Call the user's sample callback. A failing callback must not fail the request."""
        try:
            return self.sample(scope)
        except Exception:  # noqa: BLE001
            logger.exception("Traceveil sample callback failed; request not traced")
            return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        """Trace an HTTP request and persist its execution data."""
        if scope["type"] != "http" or not self._should_trace(scope):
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

                if self.add_trace_id_header:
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
                status_holder["code"] = 500  # type: ignore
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
            try:
                await run_in_threadpool(self.store.save, meta, buf)
            except Exception:  # noqa: BLE001
                logger.exception("Traceveil failed to save trace %s", request_id)
