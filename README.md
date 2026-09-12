<div align="center">

<img src="docs/logo/light.png" alt="Traceveil" width="250">

### Per-request execution tracing for Python web applications

Traceveil records **what your application actually executed for a request** — including function calls, source lines, branches, return values, exceptions, and captured local/global state.

Built for Python web applications with support for **both synchronous and asynchronous FastAPI endpoints**.

</div>

---

## Why Traceveil?

Traditional application logs tell you *what happened*. Traceveil helps answer **how it happened**.

For a single request, Traceveil can show:

* Which functions were called
* Which source lines were executed
* Which `if` / `elif` / `else` branches were taken
* What values changed during execution
* What values were returned
* Where exceptions occurred
* How long the request took
* Whether the trace was truncated

This makes Traceveil useful for debugging complex backend behavior without manually adding logging statements throughout your application.

## Features

* 🔍 **Per-request execution recording**
* ⚡ **Sync and async FastAPI endpoint support**
* 🧭 **Function, line, branch, return, and exception events**
* 🧠 **Local and global state capture**
* 🔐 **Encrypted trace storage**
* 🛡️ **Automatic sensitive-value redaction**
* 🎯 **Request sampling**
* 🚫 **Path + HTTP method based trace exclusion**
* 📦 **Configurable application source roots**
* 📊 **Built-in trace dashboard**
* 🔌 **Trace-management API**
* 🏷️ **Optional `x-trace-id` response header**
* 🔒 **FastAPI dependencies for protecting Traceveil routes**
* 🚀 **Python 3.14+ with `sys.monitoring`**

## Installation

Install Traceveil with FastAPI support:

```bash
pip install "traceveil[fastapi]"
```

Or with `uv`:

```bash
uv add "traceveil[fastapi]"
```

Or with Poetry:

```bash
poetry add "traceveil[fastapi]"
```

## Quick Start

```python
import os

from fastapi import FastAPI

from traceveil import TraceStore
from traceveil.fastapi import configure_traceveil

app = FastAPI()

store = TraceStore(
    trace_encryption_key=os.environ["TRACE_ENCRYPTION_KEY"],
)

bypass_traceveil = configure_traceveil(
    app,
    store,
    trace_roots=(os.path.dirname(__file__),),
    mount=True,
    add_trace_id_header=True,
)
```

Traceveil can trace both normal synchronous endpoints and asynchronous endpoints:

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

The same request tracing system handles both execution models.

## Configuration

`configure_traceveil()` provides several options for controlling tracing and the Traceveil interface.

```python
configure_traceveil(
    app,
    store,
    trace_roots=(os.path.dirname(__file__),),
    capture_lines=True,
    sample=lambda scope: True,
    max_events=5000,
    ignore_paths={
        "/health": {"GET"},
        "/metrics": {"GET"},
    },
    dependencies=[],
    enabled=True,
    mount=False,
    add_trace_id_header=False,
)
```

### `trace_roots`

Directories containing application source code that should be traced.

```python
trace_roots = (os.path.dirname(__file__),)
```

Only code inside the configured application roots is considered for tracing. Python environment and installed-package code is excluded automatically.

### `capture_lines`

Controls whether individual source-line execution events are captured.

```python
capture_lines = True
```

Disable line capture when you want to reduce trace volume and overhead.

### `sample`

Controls which incoming requests should be traced.

```python
def sample(scope):
    return scope.get("path") == "/users"
```

Requests for which `sample()` returns `False` are passed through without creating a trace.

### `ignore_paths`

Exclude specific paths and HTTP methods from tracing.

```python
ignore_paths = {
    "/health": {"GET"},
    "/metrics": {"GET"},
    "/admin": {"POST", "DELETE"},
}
```

Use `"*"` to exclude every HTTP method for a path:

```python
ignore_paths = {
    "/health": {"*"},
}
```

HTTP methods are case-insensitive.

This allows you to ignore one method while still tracing another method on the same path:

```python
ignore_paths = {
    "/users": {"POST"},
}
```

In this example:

```text
GET  /users   -> traced
POST /users   -> ignored
```

Traceveil's own reserved `/traceveil` prefix is automatically excluded from application tracing.

### `max_events`

Limits the number of events stored for a request.

```python
max_events = 5000
```

When the limit is reached, Traceveil stops recording additional events and marks the trace as truncated.

### `enabled`

Controls whether Traceveil is active.

```python
enabled = True
```

When disabled, Traceveil does not install its tracing middleware or mount its routes.

This makes it possible to keep Traceveil configuration in your application while disabling it through configuration or environment-specific settings.

### `mount`

Controls whether the Traceveil dashboard and API are registered.

```python
mount = True
```

When enabled:

```text
/traceveil
/traceveil/api
```

are available.

The routes are **not mounted by default**.

Even when `mount=False`, `/traceveil` remains a reserved path so application middleware can avoid overlapping Traceveil's route space.

### `add_trace_id_header`

Adds the trace ID to responses for traced requests.

```python
add_trace_id_header = True
```

The response contains:

```text
x-trace-id: <trace-id>
```

This makes it easy to correlate a client request with its Traceveil record.

### `dependencies`

FastAPI dependencies can be applied to the Traceveil dashboard and API.

```python
from fastapi import Depends

configure_traceveil(
    app,
    store,
    mount=True,
    dependencies=[Depends(require_admin)],
)
```

This is strongly recommended when exposing Traceveil in environments where untrusted users can access the application.

## Dashboard

When `mount=True`, open:

```text
http://127.0.0.1:8000/traceveil
```

The dashboard provides an interface for browsing captured requests and inspecting their execution events.

A typical trace contains information such as:

```text
Request
├── method
├── path
├── duration
├── status code
├── exception
└── events
    ├── call
    ├── line
    ├── branch
    ├── return
    └── exception
```

## Trace API

The trace-management API is available under:

```text
/traceveil/api
```

It can be used to:

* List captured traces
* Filter traces
* Retrieve an individual trace
* Delete traces
* Delete all traces

For example:

```bash
curl http://127.0.0.1:8000/traceveil/api
```

If `add_trace_id_header=True`, you can use the returned response header to locate the corresponding trace:

```text
x-trace-id: 01J...
```

## Bypassing Traceveil Routes

`configure_traceveil()` returns a `bypass_traceveil` callable.

Use it from application middleware that should not process Traceveil's reserved routes.

```python
bypass_traceveil = configure_traceveil(
    app,
    store,
    mount=True,
)
```

Then:

```python
if bypass_traceveil(path):
    await self.app(scope, receive, send)
    return
```

The matcher recognizes the reserved Traceveil prefix:

```python
bypass_traceveil("/traceveil")
# True

bypass_traceveil("/traceveil/api")
# True

bypass_traceveil("/traceveil/api/123")
# True

bypass_traceveil("/traceveilfoo")
# False

bypass_traceveil("/users")
# False
```

This is useful for middleware such as:

* Rate limiting
* Authentication
* Request processing
* Application-level logging
* Other middleware that should not interfere with Traceveil

## Security & Privacy

Traceveil captures runtime application state, which can contain sensitive information.

Traceveil includes a redaction layer for sensitive values such as:

```text
password
secret
token
api_key
authorization
credential
private_key
ssn
card
```

Trace data is also stored using encrypted fields when encryption is configured.

You should still treat the Traceveil database as sensitive application data.

If the Traceveil dashboard or API is mounted, protect it with appropriate FastAPI dependencies:

```python
from fastapi import Depends

configure_traceveil(
    app,
    store,
    mount=True,
    dependencies=[Depends(require_admin)],
)
```

## Production Usage

Traceveil can be enabled in production, but tracing should be configured according to the amount of execution data your application generates.

For example:

```python
configure_traceveil(
    app,
    store,
    trace_roots=(os.path.dirname(__file__),),
    enabled=True,
    mount=True,
    dependencies=[Depends(require_admin)],
    capture_lines=False,
    max_events=2000,
)
```

Consider:

* Limiting `trace_roots` to application code
* Using `sample` to trace only relevant requests
* Excluding health checks and metrics
* Disabling line capture when detailed line-level information is unnecessary
* Setting a reasonable `max_events`
* Protecting the Traceveil dashboard and API
* Using encrypted trace storage

## Architecture

Traceveil instruments application requests using Python's `sys.monitoring` API.

The tracing layer records execution events while the request is running and associates those events with the active request context.

The resulting trace is persisted by `TraceStore` and can then be inspected through the Traceveil API or dashboard.

The same tracing architecture supports:

```text
FastAPI
  │
  ├── synchronous endpoint
  │       │
  │       └── sys.monitoring
  │
  └── asynchronous endpoint
          │
          └── sys.monitoring
                  │
                  ▼
             Trace events
                  │
                  ▼
              TraceStore
                  │
             ┌────┴────┐
             ▼         ▼
         Trace API   Dashboard
```

## Requirements

* Python **3.14+**
* FastAPI
* SQLAlchemy
* Cryptography

FastAPI integration is installed through:

```bash
pip install "traceveil[fastapi]"
```

## Development

Clone the repository and install development dependencies with `uv`:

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

## License

Traceveil is open source. See the repository license for details.
