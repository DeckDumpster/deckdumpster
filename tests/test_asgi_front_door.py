"""The ASGI front door and the tenant binding (multi-tenancy N3).

Tier 1 — no container, no network. The app is driven in-process through
Starlette's TestClient, so no port is bound.
"""

import contextvars
import sqlite3

import pytest
from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.native_reply import Json, tenant_opener
from mtg_collector.routes import catalog
from mtg_collector.tenancy import (
    NoTenantError,
    SingleTenantResolver,
    TenantId,
    current_tenant,
)


@pytest.fixture
def static_dir(tmp_path):
    d = tmp_path / "static"
    d.mkdir()
    (d / "home.html").write_text("<html>home</html>")
    return d


@pytest.fixture
def client(static_dir, tmp_path):
    app = create_app(None, static_dir, str(tmp_path / "c.sqlite"))
    return TestClient(app)


def test_tenant_id_cannot_be_constructed_by_a_caller():
    with pytest.raises(TypeError):
        TenantId("someone-else")


def test_current_tenant_raises_outside_a_request():
    with pytest.raises(NoTenantError):
        contextvars.Context().run(current_tenant)


def test_get_conn_raises_outside_a_request(tmp_path):
    db = tmp_path / "c.sqlite"
    sqlite3.connect(db).close()
    with pytest.raises(NoTenantError):
        contextvars.Context().run(tenant_opener(str(db)))


def test_single_tenant_resolver_always_returns_the_configured_tenant():
    r = SingleTenantResolver("only")
    assert r.resolve({}) == r.resolve({"path": "/x"})
    assert r.resolve({}).value == "only"


def test_request_runs_inside_a_bound_tenant(static_dir, tmp_path, monkeypatch):
    seen = []

    def spy(generator):
        seen.append(current_tenant().value)
        return Json({"ok": True})

    monkeypatch.setattr(catalog, "booster_set_list", spy)
    app = create_app(None, static_dir, str(tmp_path / "c.sqlite"),
                     resolver=SingleTenantResolver("t1"))
    r = TestClient(app).get("/api/sets")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert seen == ["t1"]


def test_query_and_headers_reach_the_route(client, monkeypatch):
    got = {}

    def spy(get_conn, set_code, params):
        got["params"] = params
        return Json({"n": 1})

    def answering(request, result):
        got["accept"] = request.headers.get("Accept-Language")
        return respond(request, result)

    respond = catalog.respond
    monkeypatch.setattr(catalog, "set_browse", spy)
    monkeypatch.setattr(catalog, "respond", answering)
    r = client.get("/api/set-browse/xyz?q=t%3Acat&limit=5", headers={"Accept-Language": "xx"})
    assert r.status_code == 200
    assert got["params"] == {"q": ["t:cat"], "limit": ["5"]}
    assert got["accept"] == "xx"
    assert r.headers["cache-control"] == "private, no-cache"


def test_post_body_reaches_the_route(client, monkeypatch):
    got = {}

    def spy(get_conn, data):
        got["body"] = data
        return Json({})

    monkeypatch.setattr(catalog, "set_value", spy)
    r = client.post("/api/set-value-data", content=b'{"a": 1}')
    assert r.status_code == 200
    assert got["body"] == {"a": 1}


def test_a_page_is_served_with_its_cache_headers(client, static_dir):
    (static_dir / "index.html").write_text("<p>x</p>")
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["etag"]
    assert r.headers["cache-control"] == "public, no-cache"
    again = client.get("/", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and again.content == b""


def test_a_route_crash_is_a_visible_500(client, monkeypatch):
    def boom(generator):
        raise RuntimeError("boom")

    monkeypatch.setattr(catalog, "booster_set_list", boom)
    c = TestClient(client.app, raise_server_exceptions=False)
    assert c.get("/api/sets").status_code == 500


def test_there_are_no_framework_doc_routes(client):
    paths = {getattr(r, "path", None) for r in client.app.routes}
    assert "/docs" not in paths and "/openapi.json" not in paths
