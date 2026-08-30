from collections.abc import Callable

SkipPath = Callable[[str], bool]


class RateLimitMiddleware:
    def __init__(
        self,
        app,
        *,
        bypass_paths: list[SkipPath] | None = None,
    ):
        self.app = app
        self.bypass_paths = bypass_paths or []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        if any(bypass(path) for bypass in self.bypass_paths):
            print(f"[RateLimit] Bypassing this middleware for path: {path}")
            await self.app(scope, receive, send)

            return

        print(f"[RateLimit] Processing path: {path}")

        await self.app(scope, receive, send)
