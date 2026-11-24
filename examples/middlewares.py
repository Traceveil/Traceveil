from collections.abc import Callable

from starlette.types import ASGIApp, Receive, Scope, Send


class RateLimitMiddleware:
    def __init__(
        self, app: ASGIApp, *, skip_paths: Callable[[str], bool] = lambda _: False
    ):
        self.app = app
        self.skip_paths = skip_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        if self.skip_paths(path):
            print(f"[RateLimit] Bypassing this middleware for path: {path}")
            await self.app(scope, receive, send)

            return

        print(f"[RateLimit] Processing path: {path}")

        await self.app(scope, receive, send)
