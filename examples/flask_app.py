from config import get_settings
from flask import Flask

from traceveil.flask import FlaskTraceveil
from traceveil.store import TraceStore

app = Flask(__name__)

settings = get_settings()


store = TraceStore(
    trace_encryption_key=settings.TRACE_ENCRYPTION_KEY,
    database_url=settings.DATABASE_URL,
)

traceveil = FlaskTraceveil(
    store,
    trace_roots=["."],
    add_trace_id_header=True,
)

traceveil.init_app(app, enabled=True)


@app.get("/")
def home():
    return {"message": "Hello from Flask!"}


if __name__ == "__main__":
    app.run(debug=True, port=5000)
