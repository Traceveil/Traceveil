from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, SecretStr

router = APIRouter(prefix="/sensitive")

_SECRET_STR = "super_secret"

_EXTRA_DETAILS = {
    "cookies": {
        "access_token": _SECRET_STR,
    },
    "api_key": _SECRET_STR,
    "username": "_user",
}


class LoginRequest(BaseModel):
    username: str = "_user"
    password: SecretStr = SecretStr(_SECRET_STR)
    api_key: SecretStr = SecretStr(_SECRET_STR)


class Tokens(BaseModel):
    access_token: SecretStr
    refresh_token: SecretStr


class LoginResponse(BaseModel):
    username: str
    cookies: Tokens


@router.post("/pydantic/login", response_model=LoginResponse)
async def pydantic_login(request: LoginRequest):
    username = request.username

    return LoginResponse(
        username=username,
        cookies=Tokens(
            access_token=_SECRET_STR,  # type: ignore
            refresh_token=_SECRET_STR,  # type: ignore
        ),
    )


@router.post("/plain/login")
async def plain_login(username: str = "_user", password: str = "super_secret"):

    return {
        "username": username,
        "password": password,
        "extra_details": _EXTRA_DETAILS,
    }


@router.post("/json/login")
async def json_login(username: str = "_user", password: str = "super_secret"):

    return JSONResponse(
        content={
            "username": username,
            "password": password,
            "extra_details": _EXTRA_DETAILS,
        },
        status_code=200,
    )
