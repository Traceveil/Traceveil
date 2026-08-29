from functools import wraps

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()


def modify_req_res(func):
    @wraps(func)
    async def wrapper(request: Request, *args, **kwargs):
        request.state.custom_user = "Guest_User"

        response = await func(request, *args, **kwargs)

        if isinstance(response, dict):
            response["processed_by"] = "Custom_Decorator"
            response["status"] = "Success"
            return JSONResponse(content=response)

        return response

    return wrapper


@router.get("/data")
@modify_req_res
async def get_data(request: Request):
    user = request.state.custom_user

    return {"message": f"Hello {user}"}
