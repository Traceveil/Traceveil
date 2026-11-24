import asyncio

from fastapi import APIRouter, HTTPException, UploadFile

router = APIRouter(tags=["Basics"])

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


@router.post("/uploadfile/")
async def create_upload_file(file: UploadFile):
    return {"filename": file.filename}


@router.get("/branch")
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


@router.get("/checkout")
async def checkout(user_id: int = 1, price: float = 100):

    user = await load_user(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    final_price = calculate_discount(price, user["member"])
    return {"user": user["name"], "final_price": final_price}


@router.get("/broken")
async def broken(user_id: int = 99):
    user = await load_user(user_id)
    # will raise if user_id isn't in the dict -- deliberate, to show exception capture
    return {"member": user["member"]}  # type: ignore


@router.get("/slow_checkout")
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
