from collections.abc import Callable

from starlette.types import ASGIApp

SkipPath = Callable[[str], bool]


class RateLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        skip_paths: list[SkipPath] | None = None,
    ):
        self.app = app
        self.skip_paths = skip_paths or []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        if any(bypass(path) for bypass in self.skip_paths):
            print(f"[RateLimit] Bypassing this middleware for path: {path}")
            await self.app(scope, receive, send)

            return

        print(f"[RateLimit] Processing path: {path}")

        await self.app(scope, receive, send)
