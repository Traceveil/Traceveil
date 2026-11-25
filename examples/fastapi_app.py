import os
import secrets
import sys
from pathlib import Path
from typing import Annotated

from app.api.basics import router as basics_router
from app.api.circular import router as circular_router
from app.api.decorator import router as decorator_router
from app.api.sensitive import router as sensitive_router
from app.api.tour import router as tour_router
from app.middlewares import RateLimitMiddleware
from config import get_settings
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPBasic, HTTPBasicCredentials

# Make traceveil importable when the package isn't installed.
# Must run before any `traceveil` import.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


from traceveil import TraceStore
from traceveil.integrations import FastAPITraceveil, IgnoredPath

settings = get_settings()
app = FastAPI(title="Traceveil examples")

store = TraceStore(
    trace_encryption_key=settings.TRACE_ENCRYPTION_KEY,
    database_url=settings.DATABASE_URL,
)

# --- Traceveil -------------------------------------------------------------
tv = FastAPITraceveil(
    store,
    trace_roots=[os.path.dirname(__file__)],
    ignore_paths=[
        IgnoredPath(path=app.docs_url),
        IgnoredPath(path=app.openapi_url),
        IgnoredPath(path=app.redoc_url),
        IgnoredPath(path=app.swagger_ui_oauth2_redirect_url),
        # Ignore only some methods:
        # IgnoredPath(path="/checkout", methods={"POST"}),
    ],
    add_trace_id_header=True,  # every traced response carries x-trace-id
)

# Traces can contain sensitive data, so protect the dashboard and API.
# Basic auth works in a browser (it prompts), unlike a custom header.
_basic = HTTPBasic()


def require_dashboard_auth(
    creds: Annotated[HTTPBasicCredentials, Depends(_basic)],
) -> None:
    username = settings.TRACEVEIL_DASHBOARD_USERNAME or ""
    password = (
        settings.TRACEVEIL_DASHBOARD_PASSWORD.get_secret_value()
        if settings.TRACEVEIL_DASHBOARD_PASSWORD
        else ""
    )

    # Encode to bytes: compare_digest raises TypeError on non-ASCII str.
    ok = secrets.compare_digest(
        creds.username.encode(), username.encode()
    ) & secrets.compare_digest(creds.password.encode(), password.encode())

    if not (username and password and ok):
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )


# --- Your own middleware ---------------------------------------------------
# Must be registered before init_app. Uses bypass_traceveil to exclude
# Traceveil's internal routes from rate limiting.
# Docs: https://traceveil.mintlify.site/frameworks/fastapi#middleware
app.add_middleware(RateLimitMiddleware, skip_paths=tv.bypass_traceveil)

tv.init_app(
    app,
    enabled=settings.TRACEVEIL_ENABLED,
    dependencies=[Depends(require_dashboard_auth)],
)

# --- Examples --------------------------------------------------------------
app.include_router(basics_router)
app.include_router(tour_router)
app.include_router(sensitive_router, tags=["Secret checks"])
app.include_router(circular_router, tags=["Circular references traces"])
app.include_router(decorator_router, tags=["Trace decorator behavior"])
