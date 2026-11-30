from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from flask import Flask, abort, request

from traceveil.context import current_buffer
from traceveil.flask import FlaskTraceveil, IgnoredPath
from traceveil.store import TraceStore

if TYPE_CHECKING:
    from traceveil import TraceStore

TRACE_ROOTS = (str(Path(__file__)),)


def create_traceveil(store: TraceStore, **kwargs) -> FlaskTraceveil:
    """Build a FlaskTraceveil with the test trace roots."""
    kwargs.setdefault("trace_roots", TRACE_ROOTS)
    return FlaskTraceveil(store, **kwargs)


def create_app() -> Flask:
    app = Flask(__name__)
    return app


def save_trace(
    store: TraceStore,
    request_id: str,
    *,
    path: str,
    method: str = "GET",
    started_at: str = "2026-08-27T10:00:00",
):
    class Buffer:
        def __init__(self, request_id: str):
            self.request_id = request_id
            self.events = [
                {
                    "seq": 2,
                    "type": "line",
                    "func": "handler",
                    "file": "app.py",
                    "line": 12,
                    "ts_ms": 2.0,
                    "data": {"message": "second"},
                },
                {
                    "seq": 1,
                    "type": "line",
                    "func": "handler",
                    "file": "app.py",
                    "line": 11,
                    "ts_ms": 1.0,
                    "data": {"message": "first"},
                },
            ]
            self.truncated = False

    store.save(
        {
            "id": request_id,
            "method": method,
            "path": path,
            "query_string": "token=secret",
            "remote_addr": "127.0.0.1",
            "started_at": started_at,
            "duration_ms": 12.5,
            "status_code": 200,
            "exception": None,
        },
        Buffer(request_id),
    )


# --------------------------------------------------------------------------
# init_app: enabling, disabling, guards
# --------------------------------------------------------------------------
def test_init_app_disabled_registers_no_routes_but_keeps_prefix_reserved(
    trace_store: TraceStore,
):
    app = create_app()
    traceveil = create_traceveil(trace_store)

    traceveil.init_app(app, enabled=False)

    client = app.test_client()

    assert client.get(traceveil.prefix).status_code == 404
    assert client.get(traceveil.api_base_url).status_code == 404
    assert traceveil.bypass_traceveil(traceveil.prefix) is True
    assert traceveil.bypass_traceveil(traceveil.api_base_url) is True


def test_init_app_is_disabled_by_default(trace_store: TraceStore):
    app = create_app()
    traceveil = create_traceveil(trace_store)

    traceveil.init_app(app)

    assert app.test_client().get(traceveil.prefix).status_code == 404


def test_init_app_raises_when_called_twice_on_same_app(trace_store: TraceStore):
    app = create_app()
    traceveil = create_traceveil(trace_store)

    traceveil.init_app(app, enabled=True)

    with pytest.raises(RuntimeError):
        traceveil.init_app(app, enabled=True)


def test_init_app_can_be_used_on_multiple_apps(trace_store: TraceStore):
    traceveil = create_traceveil(trace_store)
    app_one, app_two = create_app(), create_app()

    traceveil.init_app(app_one, enabled=True)
    traceveil.init_app(app_two, enabled=True)

    assert app_one.test_client().get(traceveil.prefix).status_code == 200
    assert app_two.test_client().get(traceveil.prefix).status_code == 200


def test_add_middleware_raises_when_called_twice_on_same_app(trace_store: TraceStore):
    app = create_app()
    traceveil = create_traceveil(trace_store)

    traceveil.add_middleware(app)

    with pytest.raises(RuntimeError):
        traceveil.add_middleware(app)


def test_init_app_after_manual_add_middleware_raises_and_leaves_no_routes(
    trace_store: TraceStore,
):
    app = create_app()
    traceveil = create_traceveil(trace_store)

    traceveil.add_middleware(app)

    with pytest.raises(RuntimeError):
        traceveil.init_app(app, enabled=True)

    assert app.test_client().get(traceveil.prefix).status_code == 404


def test_prefix_must_not_be_root(trace_store: TraceStore):
    with pytest.raises(ValueError):
        create_traceveil(trace_store, prefix="/")


# --------------------------------------------------------------------------
# before_request (authentication)
# --------------------------------------------------------------------------
def test_init_app_applies_before_request_to_dashboard_and_api(trace_store: TraceStore):
    app = create_app()
    traceveil = create_traceveil(trace_store)

    def require_access():
        if request.headers.get("x-traceveil-auth") != "allowed":
            abort(403)

    traceveil.init_app(app, enabled=True, before_request=[require_access])

    client = app.test_client()

    assert client.get(traceveil.prefix).status_code == 403
    assert client.get(traceveil.api_base_url).status_code == 403
    assert client.delete(traceveil.api_base_url).status_code == 403

    headers = {"x-traceveil-auth": "allowed"}

    assert client.get(traceveil.prefix, headers=headers).status_code == 200
    assert client.get(traceveil.api_base_url, headers=headers).status_code == 200
    assert client.delete(traceveil.api_base_url, headers=headers).status_code == 200


def test_before_request_does_not_affect_application_routes(trace_store: TraceStore):
    app = create_app()

    @app.get("/hello")
    def hello():
        return {"message": "hello"}

    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True, before_request=[lambda: abort(403)])

    assert app.test_client().get("/hello").status_code == 200


# --------------------------------------------------------------------------
# Prefix, dashboard and bypass
# --------------------------------------------------------------------------
def test_dashboard_and_api_are_served_and_bypass_matches_reserved_paths(
    trace_store: TraceStore,
):
    app = create_app()
    traceveil = create_traceveil(trace_store)

    traceveil.init_app(app, enabled=True)

    client = app.test_client()

    assert client.get(traceveil.prefix).status_code == 200
    assert client.get(traceveil.prefix + "/").status_code == 200
    assert client.get(traceveil.api_base_url).status_code == 200

    assert traceveil.bypass_traceveil(f"{traceveil.api_base_url}/123") is True
    assert traceveil.bypass_traceveil(f"{traceveil.prefix}foo") is False
    assert traceveil.bypass_traceveil("/hello") is False


def test_custom_prefix_moves_dashboard_api_and_reserved_paths(trace_store: TraceStore):
    app = create_app()
    traceveil = create_traceveil(trace_store, prefix="/_debug/traces")

    traceveil.init_app(app, enabled=True)

    client = app.test_client()

    assert traceveil.api_base_url == "/_debug/traces/api"
    assert client.get("/_debug/traces").status_code == 200
    assert client.get("/_debug/traces/api").status_code == 200
    assert client.get("/traceveil").status_code == 404


def test_dashboard_html_points_to_configured_api_base_url(trace_store: TraceStore):
    app = create_app()
    traceveil = create_traceveil(trace_store, prefix="/_debug/traces")

    traceveil.init_app(app, enabled=True)

    response = app.test_client().get(traceveil.prefix)

    assert response.mimetype == "text/html"
    html = response.get_data(as_text=True)
    assert "{{API_BASE_URL}}" not in html
    assert traceveil.api_base_url in html


# --------------------------------------------------------------------------
# Tracing behavior
# --------------------------------------------------------------------------
def test_traces_requests_and_respects_ignore_paths_and_methods(trace_store: TraceStore):
    app = create_app()

    @app.route("/hello", methods=["GET", "POST"])
    def hello():
        traced = current_buffer.get() is not None
        assert traced is (request.method == "GET")
        return {"message": "hello"}

    @app.get("/ignored-all-methods")
    def ignored():
        assert current_buffer.get() is None
        return {"message": "ignored"}

    traceveil = create_traceveil(
        trace_store,
        ignore_paths=[
            IgnoredPath(path="/ignored-all-methods"),
            IgnoredPath(path="/hello", methods={"POST"}),
        ],
        add_trace_id_header=True,
    )
    traceveil.init_app(app, enabled=True)

    client = app.test_client()

    assert client.get("/ignored-all-methods").headers.get("x-trace-id") is None

    get_response = client.get("/hello?name=ada")
    assert get_response.status_code == 200
    trace_id = get_response.headers.get("x-trace-id")
    assert trace_id

    assert client.post("/hello").headers.get("x-trace-id") is None

    results = client.get(traceveil.api_base_url).get_json()

    traces = results["items"]

    assert [t["id"] for t in traces] == [trace_id]
    assert traces[0]["method"] == "GET"
    assert traces[0]["path"] == "/hello"
    assert traces[0]["query_string"] == "name=ada"
    assert traces[0]["status_code"] == 200
    assert traces[0]["exception"] is None


def test_does_not_trace_requests_when_sample_returns_false(trace_store: TraceStore):
    app = create_app()

    @app.get("/hello")
    def hello():
        assert current_buffer.get() is None
        return {"message": "hello"}

    traceveil = create_traceveil(
        trace_store, sample=lambda environ: False, add_trace_id_header=True
    )
    traceveil.init_app(app, enabled=True)

    client = app.test_client()
    response = client.get("/hello")

    assert response.status_code == 200
    assert response.headers.get("x-trace-id") is None
    assert client.get(traceveil.api_base_url).get_json()["items"] == []


def test_sample_receives_the_wsgi_environ(trace_store: TraceStore):
    app = create_app()

    @app.get("/api/items")
    def items():
        return {"ok": True}

    @app.get("/other")
    def other():
        return {"ok": True}

    traceveil = create_traceveil(
        trace_store,
        sample=lambda environ: environ["PATH_INFO"].startswith("/api/"),
        add_trace_id_header=True,
    )
    traceveil.init_app(app, enabled=True)

    client = app.test_client()

    assert client.get("/api/items").headers.get("x-trace-id")
    assert client.get("/other").headers.get("x-trace-id") is None


def test_failing_sample_does_not_fail_the_request(trace_store: TraceStore):
    app = create_app()

    @app.get("/hello")
    def hello():
        return {"message": "hello"}

    def broken_sample(environ):
        raise RuntimeError("boom")

    traceveil = create_traceveil(trace_store, sample=broken_sample)
    traceveil.init_app(app, enabled=True)

    client = app.test_client()

    assert client.get("/hello").status_code == 200
    assert client.get(traceveil.api_base_url).get_json()["items"] == []


def test_failing_store_does_not_fail_the_request(trace_store: TraceStore, monkeypatch):
    app = create_app()

    @app.get("/hello")
    def hello():
        return {"message": "hello"}

    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    def broken_save(*args, **kwargs):
        raise RuntimeError("database is down")

    monkeypatch.setattr(trace_store, "save", broken_save)

    assert app.test_client().get("/hello").status_code == 200


def test_trace_id_header_is_absent_by_default(trace_store: TraceStore):
    app = create_app()

    @app.get("/hello")
    def hello():
        return {"message": "hello"}

    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    assert "x-trace-id" not in app.test_client().get("/hello").headers


def test_unhandled_exception_is_recorded_with_500_status(trace_store: TraceStore):
    app = create_app()

    @app.get("/broken")
    def broken():
        raise ValueError("boom")

    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    client = app.test_client()

    assert client.get("/broken").status_code == 500

    [trace] = client.get(traceveil.api_base_url).get_json()["items"]

    assert trace["status_code"] == 500
    assert trace["exception"] == "ValueError: boom"


def test_http_errors_are_traced_without_an_exception(trace_store: TraceStore):
    app = create_app()

    @app.get("/missing")
    def missing():
        abort(404)

    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    client = app.test_client()

    assert client.get("/missing").status_code == 404

    [trace] = client.get(traceveil.api_base_url).get_json()["items"]

    assert trace["status_code"] == 404
    assert trace["exception"] is None


def test_traceveil_routes_are_not_traced(trace_store: TraceStore):
    app = create_app()
    traceveil = create_traceveil(trace_store, add_trace_id_header=True)
    traceveil.init_app(app, enabled=True)

    client = app.test_client()
    response = client.get(traceveil.api_base_url)

    assert "x-trace-id" not in response.headers
    assert response.get_json()["items"] == []


def test_real_tracer_records_view_events(trace_store: TraceStore):
    """Needs the real tracer: checks that the view's execution is captured."""
    app = create_app()

    @app.get("/sync")
    def sync_endpoint():
        value = 42
        return {"value": value}

    traceveil = create_traceveil(trace_store, add_trace_id_header=True)
    traceveil.init_app(app, enabled=True)

    client = app.test_client()
    trace_id = client.get("/sync").headers["x-trace-id"]
    trace = client.get(f"{traceveil.api_base_url}/{trace_id}").get_json()

    events = [e for e in trace["events"] if e["func"] == "sync_endpoint"]

    assert any(e["type"] == "call" for e in events)
    assert any(e["type"] == "return" for e in events)


def test_real_tracer_records_async_view_events(trace_store: TraceStore):
    """Needs the real tracer and ``flask[async]``. Flask runs async views in a thread."""
    app = create_app()

    @app.get("/async")
    async def async_endpoint():
        value = 7
        return {"value": value}

    traceveil = create_traceveil(trace_store, add_trace_id_header=True)
    traceveil.init_app(app, enabled=True)

    client = app.test_client()
    trace_id = client.get("/async").headers["x-trace-id"]
    trace = client.get(f"{traceveil.api_base_url}/{trace_id}").get_json()

    events = [e for e in trace["events"] if e["func"] == "async_endpoint"]

    assert any(e["type"] == "call" for e in events)


# --------------------------------------------------------------------------
# Traces API
# --------------------------------------------------------------------------
def test_api_lists_filters_and_returns_trace_details(trace_store: TraceStore):
    save_trace(trace_store, "req-1", path="/alpha", started_at="2026-08-27T08:00:00")
    save_trace(trace_store, "req-2", path="/beta", started_at="2026-08-27T10:00:00")
    save_trace(
        trace_store,
        "req-3",
        path="/gamma",
        method="POST",
        started_at="2026-08-27T11:00:00",
    )

    app = create_app()
    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    client, api = app.test_client(), traceveil.api_base_url

    response = client.get(api, query_string={"per_page": 2})
    assert response.status_code == 200
    assert [item["id"] for item in response.get_json()["items"]] == ["req-3", "req-2"]
    assert response.get_json()["total"] == 3
    assert response.get_json()["total_pages"] == 2

    response = client.get(api, query_string={"q": "beta"})
    assert [item["id"] for item in response.get_json()["items"]] == ["req-2"]
    assert response.get_json()["total"] == 1
    assert response.get_json()["total_pages"] == 1

    body = client.get(f"{api}/req-1").get_json()

    assert body["request"]["id"] == "req-1"
    assert body["request"]["path"] == "/alpha"
    assert body["request"]["query_string"] == "token=secret"
    assert [e["seq"] for e in body["events"]] == [1, 2]
    assert body["events"][0]["data"] == '{"message": "first"}'


@pytest.mark.parametrize("per_page", ["0", "501", "abc"])
def test_api_rejects_invalid_per_page(trace_store: TraceStore, per_page):
    app = create_app()
    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    response = app.test_client().get(
        traceveil.api_base_url, query_string={"per_page": per_page}
    )

    assert response.status_code == 422


def test_api_deletes_single_trace_and_all_traces(trace_store: TraceStore):
    save_trace(trace_store, "req-1", path="/alpha")
    save_trace(trace_store, "req-2", path="/beta")

    app = create_app()
    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    client, api = app.test_client(), traceveil.api_base_url

    response = client.delete(f"{api}/req-1")
    assert response.get_json() == {"deleted": True, "request_id": "req-1"}

    response = client.delete(api)
    assert response.get_json() == {"deleted": True, "count": 1}


def test_api_returns_404_for_missing_trace(trace_store: TraceStore):
    app = create_app()
    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    client, api = app.test_client(), traceveil.api_base_url

    for response in (client.get(f"{api}/missing"), client.delete(f"{api}/missing")):
        assert response.status_code == 404
        assert response.get_json()["detail"] == "Trace not found"


def test_api_keeps_response_key_order(trace_store: TraceStore):
    save_trace(trace_store, "req-1", path="/alpha")

    app = create_app()
    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    body = app.test_client().get(f"{traceveil.api_base_url}/req-1").get_json()

    # Same order as the FastAPI integration, not alphabetical.
    assert list(body["request"])[:3] == ["id", "method", "path"]
    assert list(body["events"][0])[:3] == ["seq", "type", "func"]
