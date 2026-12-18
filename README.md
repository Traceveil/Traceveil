<div align="center">
<img src="https://mintcdn.com/traceveil/v1/logo/dark.svg" alt="Traceveil" width="550">

### Per-request execution tracing for Python web applications

Traceveil records **what your application actually executed for a request** — including function calls, source lines, branches, return values, exceptions, and runtime state.
    <p align="center">
        <img src="https://img.shields.io/badge/Python-3.14-3776AB?style=flat&logo=python&logoColor=white" />
        <img src="https://img.shields.io/badge/FastAPI-009688?style=flat&logo=fastapi&logoColor=white" />
        <!-- <img src="https://img.shields.io/badge/Django-092E20?style=flat&logo=django&logoColor=white" /> -->
        <img src="https://img.shields.io/badge/flask-65b1d7?style=flat&logo=flask&logoColor=white" />
    </p>
</div>

---

## What is Traceveil?

Traceveil helps you understand **how a request was executed**, not just what the application logged.

For each traced request, Traceveil can record:

* Function calls and returns
* Executed source lines
* `if` / `elif` / `else` branches
* Local and optional global state
* Return values
* Exceptions
* Request duration
* Trace truncation

Traceveil uses Python's `sys.monitoring` API and supports both **synchronous and asynchronous FastAPI endpoints**.

## Installation

Install Traceveil with the extra for your framework:

```bash
pip install "traceveil-py[fastapi]"   # FastAPI
pip install "traceveil-py[flask]"     # Flask
```

With `uv`:

```bash
uv add "traceveil-py[fastapi]"
uv add "traceveil-py[flask]"
```

### Choosing a database

Traceveil stores traces in a database you choose, through its URL. SQLite works without anything extra. For PostgreSQL or Supabase, add the `postgres` extra to your framework extra:

```bash
pip install "traceveil-py[fastapi,postgres]"
uv add "traceveil-py[flask,postgres]"
```

| Extra | Installs |
| --- | --- |
| `fastapi` | FastAPI integration |
| `flask` | Flask integration |
| `postgres` | PostgreSQL drivers (PostgreSQL and Supabase) |
| `all` | Everything above |

## Quick Start

A minimal FastAPI setup:

```python
import os

from fastapi import Depends, FastAPI
from traceveil import TraceStore
from traceveil.fastapi import FastAPITraceveil

app = FastAPI()

store = TraceStore(
    trace_encryption_key=os.environ["TRACE_ENCRYPTION_KEY"],
    database_url=os.environ["DATABASE_URL"],
)

traceveil = FastAPITraceveil(
    store,
    trace_roots=[os.path.dirname(__file__)],
)

traceveil.init_app(
    app,
    dependencies=[Depends(require_admin)],  # your own auth dependency
    enabled=True,  # By default: False
)
```

`init_app` adds the tracing middleware and mounts the dashboard and API at `/traceveil` (configurable with `prefix`).

> **Security:** Traces can contain sensitive data. Always protect the dashboard and API with `dependencies`, and disable Traceveil in production with `init_app(app, enabled=False)` unless you need it there.

Traceveil can trace both synchronous and asynchronous endpoints:

```python
@app.get("/sync")
def sync_endpoint():
    value = 10

    if value > 5:
        return {"result": "large"}


@app.get("/async")
async def async_endpoint():
    value = 10

    if value > 5:
        return {"result": "large"}
```

After calling `init_app`, the Traceveil dashboard is available at:

```text
/traceveil
```

For complete FastAPI configuration and setup options, see the [FastAPI documentation](https://traceveil.mintlify.site/frameworks/fastapi).

## Framework Documentation

* [FastAPI](https://traceveil.mintlify.site/frameworks/fastapi)
* [Flask](https://traceveil.mintlify.site/frameworks/flask)
<!-- * [Django](https://traceveil.mintlify.site/frameworks/django) -->
* [Python](https://traceveil.mintlify.site/frameworks/python)

The documentation covers framework-specific setup, configuration, tracing behavior, security, and available options.

## Run the Example

Traceveil includes an example application in the `examples` directory.

From the repository root:

```bash
cd examples/
uv run fastapi dev fastapi_app.py
```

Follow the output from the script to access the example application and Traceveil dashboard.

## Run Tests

Install the development dependencies:

```bash
uv sync
```

Run the test suite:

```bash
uv run pytest
```

Run linting:

```bash
uv run ruff check .
```

## Run the Documentation

The documentation site is built with Mintlify.

From the repository root:

```bash
cd docs/
mint dev
```

The local documentation server will provide the URL for viewing the docs.

## License

MIT
