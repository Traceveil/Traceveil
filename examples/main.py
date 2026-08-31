import asyncio
import os

from app.api.circular import router as circular_api_router
from app.api.decorator import router as decorator_api_router
from app.api.sensitive import router as secrets_api_router
from config import get_settings
from fastapi import FastAPI, HTTPException
from middlewares import RateLimitMiddleware

from traceveil import TraceStore
from traceveil.fastapi import configure_traceveil

settings = get_settings()

app = FastAPI()

store = TraceStore(
    dev_mode=settings.is_dev,
    trace_encryption_key=settings.trace_encryption_key,
)

bypass_paths = configure_traceveil(
    app,
    store,
    ignore_paths=[
        app.docs_url,
        app.openapi_url,
        app.redoc_url,
        app.swagger_ui_oauth2_redirect_url,
    ],
    trace_roots=[os.path.dirname(__file__)],
)

app.add_middleware(
    RateLimitMiddleware,
    skip_paths=[bypass_paths],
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


# Synchronous endpoint
@app.post("/sync/process")
def process_data(user_id: int = 1, price: float = 100) -> dict:
    DEFAULT_RESPONSE = {
        "status": "success",
        "message": "Processed successfully",
        "code": 200,
        "data": {},
    }
    return {**DEFAULT_RESPONSE, "data": {"user_id": user_id, "price": price}}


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
