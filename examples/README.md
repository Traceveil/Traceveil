## Run the Examples

The `examples` directory has a FastAPI app and a Flask app. Both trace requests and serve the Traceveil dashboard.

### 1. Set up

From the repository root, install the dependencies and move into the examples directory:

```bash
uv sync
cd examples
```

Create `examples/.env`:

```env
TRACE_ENCRYPTION_KEY=<your Fernet key>
DATABASE_URL=sqlite:///traceveil.db

TRACEVEIL_ENABLED=true
TRACEVEIL_DASHBOARD_USERNAME=admin
TRACEVEIL_DASHBOARD_PASSWORD=change-me
```

Generate a Fernet key with:

```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

`DATABASE_URL` can be SQLite, PostgreSQL, or a Supabase connection string.

### 2. Run an example

**FastAPI**

```bash
uv run fastapi dev fastapi_app.py
```

Send a request, then open the dashboard:

```bash
curl http://127.0.0.1:8000/branch?value=7
```

Dashboard: <http://127.0.0.1:8000/traceveil>

**Flask**

```bash
uv run python flask_app.py
```

```bash
curl http://127.0.0.1:5000/
```

Dashboard: <http://127.0.0.1:5000/traceveil>

The dashboard asks for the username and password from your `.env` file.

### 3. Explore

Each request you send appears in the dashboard. Click a trace to inspect its calls, branches, values, and exceptions.

To try the Flask async view, install `flask[async]` (`uv add "flask[async]"`) and request `/async`.