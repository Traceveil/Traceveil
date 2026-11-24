from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import datetime

from traceveil.context import RequestBuffer, current_buffer
from traceveil.logger import logger
from traceveil.store import TraceStore
from traceveil.tracer import RequestTracer


class WSGITracingMiddleware:
    """Capture and persist request-level execution traces."""

    def __init__(
        self,
        app,
        tracer: RequestTracer,
        store: TraceStore,
        add_trace_id_header: bool,
        sample: Callable[[dict], bool] = lambda _: True,
    ) -> None:
        self.app = app
        self.tracer = tracer
        self.store = store
        self.sample = sample
        self.add_trace_id_header = add_trace_id_header

    def _should_trace(self, environ: dict) -> bool:
        try:
            scope = {
                "type": "http",
                "method": environ.get("REQUEST_METHOD", ""),
                "path": environ.get("PATH_INFO", ""),
                "query_string": environ.get("QUERY_STRING", ""),
                "remote_addr": environ.get("REMOTE_ADDR"),
            }

            return self.sample(scope)

        except Exception:  # noqa: BLE001
            logger.exception("Traceveil sample callback failed; request not traced")
            return False

    def __call__(self, environ, start_response):
        if not self._should_trace(environ):
            return self.app(environ, start_response)

        request_id = str(uuid.uuid4())
        buf = RequestBuffer(request_id)

        token = current_buffer.set(buf)
        self.tracer.enable()

        status_holder = {"code": None}
        exc_repr = None

        started_wall = datetime.now().astimezone().isoformat()
        start_perf = time.perf_counter()

        def wrapped_start_response(
            status,
            headers,
            exc_info=None,
        ):
            status_holder["code"] = int(status.split(" ", 1)[0])

            if self.add_trace_id_header:
                headers = [
                    *headers,
                    ("X-Trace-Id", request_id),
                ]

            return start_response(status, headers, exc_info)

        try:
            iterable = self.app(
                environ,
                wrapped_start_response,
            )

        except Exception as exc:
            exc_repr = f"{exc.__class__.__name__}: {exc}"

            if status_holder["code"] is None:
                status_holder["code"] = 500

            self._finalize(
                request_id,
                buf,
                token,
                environ,
                started_wall,
                start_perf,
                status_holder,
                exc_repr,
            )
            raise

        def generate():
            nonlocal exc_repr

            try:
                yield from iterable

            except Exception as exc:
                exc_repr = f"{exc.__class__.__name__}: {exc}"

                if status_holder["code"] is None:
                    status_holder["code"] = 500

                raise

            finally:
                if hasattr(iterable, "close"):
                    iterable.close()

                self._finalize(
                    request_id,
                    buf,
                    token,
                    environ,
                    started_wall,
                    start_perf,
                    status_holder,
                    exc_repr,
                )

        return generate()

    def _finalize(
        self,
        request_id,
        buf,
        token,
        environ,
        started_wall,
        start_perf,
        status_holder,
        exc_repr,
    ):
        self.tracer.disable()
        current_buffer.reset(token)

        meta = {
            "id": request_id,
            "method": environ.get("REQUEST_METHOD", ""),
            "path": environ.get("PATH_INFO", ""),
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
            logger.exception(
                "Traceveil failed to save trace %s",
                request_id,
            )
