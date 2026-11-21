import asyncio
import os
import sys
from pathlib import Path

from app.api.circular import router as circular_api_router
from app.api.decorator import router as decorator_api_router
from app.api.sensitive import router as secrets_api_router
from config import get_settings
from fastapi import FastAPI, HTTPException
from middlewares import RateLimitMiddleware

from traceveil import TraceStore
from traceveil.fastapi import FastAPITraceveil, IgnoredPath

# Ensure traceveil is importable even when the package isn't installed
_src = str(Path(__file__).resolve().parent.parent / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)


settings = get_settings()

app = FastAPI()

store = TraceStore(
    trace_encryption_key=settings.trace_encryption_key,
    database_url=settings.database_url,
)

tv_app = FastAPITraceveil(
    store,
    ignore_paths=[
        IgnoredPath(path=app.docs_url),
        IgnoredPath(path=app.openapi_url),
        IgnoredPath(path=app.redoc_url),
        IgnoredPath(path=app.swagger_ui_oauth2_redirect_url),
        # IgnoredPath(path="/checkout", methods={"GET"}),
    ],
    trace_roots=(os.path.dirname(__file__),),
)

tv_app.init_app(app, enabled=True)

app.add_middleware(
    RateLimitMiddleware,
    skip_paths=[
        tv_app.bypass_traceveil
    ],  # Don't enforce this middleware on traceveil app
)

USERS = {1: {"name": "Ada", "member": True}, 2: {"name": "Grace", "member": False}}


def calculate_discount(price, is_member):
    if is_member:
        rate = 0.15
    elif price > 500:
        rate = 0.10
    else:
        rate = 0.05

    return price * rate


async def load_user(user_id):
    # simulate an async DB call
    await asyncio.sleep(0.01)
    return USERS.get(user_id)


@app.get("/branch")
def branch(value: int):
    if value > 10:
        result = "large"
    elif value > 5:
        result = "medium"
    else:
        result = "small"

    if result == "large":
        result += "-nested"

    return {"result": result}


@app.get("/checkout")
async def checkout(user_id: int = 1, price: float = 100):

    user = await load_user(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    final_price = calculate_discount(price, user["member"])
    return {"user": user["name"], "final_price": final_price}


@app.get("/broken")
async def broken(user_id: int = 99):
    user = await load_user(user_id)
    # will raise if user_id isn't in the dict -- deliberate, to show exception capture
    return {"member": user["member"]}  # type: ignore


@app.get("/slow_checkout")
async def slow_checkout(user_id: int = 1, price: float = 100, delay: float = 0.0):
    """Awaits mid-request so concurrent requests interleave on the same
    event-loop thread -- this is what actually exercises the refcounted
    enable/disable and contextvar scoping."""
    user = await load_user(user_id)
    await asyncio.sleep(delay)  # <- yields control back to the event loop
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    final_price = calculate_discount(price, user["member"])
    return {"user": user["name"], "final_price": final_price, "delay": delay}


app.include_router(secrets_api_router, tags=["Secret checks"])
app.include_router(circular_api_router, tags=["Circular references traces"])
app.include_router(decorator_api_router, tags=["Trace Decorator Behavior"])
