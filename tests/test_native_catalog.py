"""The routes no other suite asks the app for, and the answers to a malformed id."""

import pytest
import requests
from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.db.connection import get_connection
from mtg_collector.db.schema import init_db


@pytest.fixture
def client(tmp_path):
    db = tmp_path / "c.sqlite"
    conn = get_connection(str(db))
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name, cards_fetched_at)"
                 " VALUES ('tst', 'Test Set', '2026-01-01')")
    conn.commit()
    conn.close()
    static = tmp_path / "static"
    static.mkdir()
    return TestClient(create_app(None, static, str(db)), raise_server_exceptions=False)


def test_cached_sets_and_prices_status(client):
    assert client.get("/api/cached-sets").json() == [{"code": "tst", "name": "Test Set"}]
    assert client.get("/api/prices-status").json() == {"available": False, "last_modified": None}


def test_search_suggest(client):
    assert client.get("/api/search-suggest?key=added&prefix=tod").json() == [
        {"value": "today", "label": "today", "hint": "Today (local)"}]


def test_settings_are_written_and_read(client):
    written = client.put("/api/settings", json={"price_sources": "ck"})
    assert written.status_code == 200 and written.json()["price_sources"] == "ck"
    assert client.get("/api/settings").json() == written.json()
    assert client.put("/api/settings", content=b"{").json() == {"error": "Invalid JSON"}
    assert client.put("/api/settings").status_code == 500


def test_shorten_answers_from_the_shortener_or_502(client, monkeypatch):
    class Reply:
        ok, text = True, "https://da.gd/x\n"

    monkeypatch.setattr(requests, "get", lambda *a, **kw: Reply())
    assert client.post("/api/shorten?url=https://example.test").json() == {
        "short_url": "https://da.gd/x"}

    def refused(*a, **kw):
        raise requests.ConnectionError("no network")

    monkeypatch.setattr(requests, "get", refused)
    failed = client.post("/api/shorten?url=https://example.test")
    assert (failed.status_code, failed.json()) == (502, {"error": "Shortening failed"})


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/orders/abc"),
    ("GET", "/api/orders/abc/cards"),
    ("GET", "/api/ingest2/images/abc"),
    ("POST", "/api/collection/receive"),
    ("POST", "/api/wishlist/abc/fulfill"),
    ("DELETE", "/api/wishlist/abc"),
    ("DELETE", "/api/collection/abc?confirm=true"),
    ("DELETE", "/api/sealed/collection/abc?confirm=true"),
])
def test_a_non_number_where_a_route_reads_one_is_a_500(client, method, path):
    assert client.request(method, path).status_code == 500


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/collection/bulk-delete"),
    ("DELETE", "/api/collection/bulk-delete?confirm=true"),
    ("GET", "/api/decks/abc"),
    ("POST", "/api/nope"),
    ("GET", "/docs"),
    ("GET", "/openapi.json"),
])
def test_a_path_nothing_serves_is_a_json_404(client, method, path):
    answered = client.request(method, path)
    assert (answered.status_code, answered.json()) == (404, {"error": "Not found"})
