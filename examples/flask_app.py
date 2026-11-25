import asyncio
import os
import secrets

from config import get_settings
from flask import Flask, Response, request

from traceveil import TraceStore
from traceveil.integrations import FlaskTraceveil

app = Flask(__name__)

settings = get_settings()


store = TraceStore(
    trace_encryption_key=settings.TRACE_ENCRYPTION_KEY,
    database_url=settings.DATABASE_URL,
)


def require_dashboard_auth():
    auth = request.authorization

    # Prompt immediately if browser hasn't sent Basic credentials yet
    if not auth or auth.type != "basic":
        return Response(
            "Authentication required",
            401,
            {"WWW-Authenticate": 'Basic realm="Traceveil"'},
        )

    username = settings.TRACEVEIL_DASHBOARD_USERNAME or ""
    password = (
        settings.TRACEVEIL_DASHBOARD_PASSWORD.get_secret_value()
        if settings.TRACEVEIL_DASHBOARD_PASSWORD
        else ""
    )

    ok = (
        auth is not None
        and auth.type == "basic"
        and secrets.compare_digest((auth.username or "").encode(), username.encode())
        & secrets.compare_digest((auth.password or "").encode(), password.encode())
    )

    if not (username and password and ok):
        return Response(
            "Unauthorized", 401, {"WWW-Authenticate": 'Basic realm="Traceveil"'}
        )

    return None


traceveil = FlaskTraceveil(
    store,
    trace_roots=[os.path.dirname(__file__)],
    add_trace_id_header=True,
)

traceveil.init_app(
    app, enabled=settings.TRACEVEIL_ENABLED, before_request=[require_dashboard_auth]
)


@app.get("/")
def home():
    return {"message": "Hello from Flask!"}


async def fetch_greeting(name: str) -> str:
    await asyncio.sleep(
        0.01
    )  # simulate an async call, such as a database or API request
    return f"Hello, {name}!"


@app.get("/async")
async def async_home():
    name = request.args.get("name", "Flask")
    greeting = await fetch_greeting(name)
    return {"message": greeting}


if __name__ == "__main__":
    app.run(debug=True, port=5000)
