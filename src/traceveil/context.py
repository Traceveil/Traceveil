from __future__ import annotations

import time
from contextvars import ContextVar

current_buffer: ContextVar = ContextVar(
    "current_buffer",
    default=None,
)


class RequestBuffer:
    __slots__ = (
        "events",
        "request_id",
        "seq",
        "start_perf",
        "truncated",
    )

    def __init__(self, request_id: str):
        self.request_id = request_id
        self.events = []
        self.seq = 0
        self.start_perf = time.perf_counter()
        self.truncated = False
