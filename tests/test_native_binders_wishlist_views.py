"""Binders, boxes, wishlist and views are native routes."""

import pytest
from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.connection import get_connection
from mtg_collector.db.schema import init_db
from tests.test_native_decks import _seed, ok, refused


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "c.sqlite"
    conn = get_connection(str(db))
    init_db(conn)
    conn.close()
    _seed(db)
    static = tmp_path / "static"
    static.mkdir()

    def legacy_hit(self):
        raise AssertionError(f"legacy handler reached for {self.command} {self.path}")

    for verb in ("do_GET", "do_POST", "do_PUT", "do_DELETE"):
        monkeypatch.setattr(cps.CrackPackHandler, verb, legacy_hit)
    return TestClient(create_app(None, static, str(db)), raise_server_exceptions=False)


def test_binders(client):
    refused(client.post("/api/binders", content="{"), 400, "Invalid JSON")
    assert client.post("/api/binders").status_code == 500
    assert client.post("/api/binders", json={"name": "B", "slots_per_page": 0}).status_code == 400
    binder = ok(client.post("/api/binders", json={"name": "B"}), 201)["id"]
    other = ok(client.post("/api/binders", json={"name": "Other"}), 201)["id"]
    url = f"/api/binders/{binder}"
    assert [b["name"] for b in ok(client.get("/api/binders?q=oth"))] == ["Other"]
    listed = client.get("/api/binders")
    assert listed.headers["cache-control"] == cps.CACHE_API
    again = client.get("/api/binders", headers={"If-None-Match": listed.headers["etag"]})
    assert again.status_code == 304
    assert ok(client.get(url))["name"] == "B"
    refused(client.get("/api/binders/999"), 404, "Binder not found")
    assert ok(client.put(url, json={"name": "C"}))["name"] == "C"
    refused(client.put("/api/binders/999", json={}), 404, "Binder not found")
    assert client.put(url, json={"slots_per_page": 0}).status_code == 400

    cards = f"{url}/cards"
    refused(client.post(cards, json={}), 400, "collection_ids is required")
    assert ok(client.post(cards, json={"collection_ids": [1, 2]})) == {"ok": True, "count": 2}
    assert client.post("/api/binders/999/cards", json={"collection_ids": [3]}).status_code == 404
    assert client.post(f"/api/binders/{other}/cards",
                       json={"collection_ids": [1]}).status_code == 409
    assert sorted(c["id"] for c in ok(client.get(cards))) == [1, 2]
    assert ok(client.put(f"{cards}/1", json={"page": 1, "slot": 1})) == {"ok": True}
    refused(client.put(f"{cards}/1", json={}), 400, "page and slot are required")
    assert client.put(f"{cards}/3", json={"page": 1, "slot": 1}).status_code == 400
    moved = client.post(f"/api/binders/{other}/cards/move", json={"collection_ids": [2]})
    assert ok(moved) == {"ok": True, "count": 1}
    removed = client.request("DELETE", cards, json={"collection_ids": [1]})
    assert ok(removed) == {"ok": True, "count": 1}
    assert ok(client.delete(url)) == {"ok": True}
    refused(client.delete(url), 404, "Binder not found")


def test_boxes(client):
    refused(client.post("/api/boxes", content="{"), 400, "Invalid JSON")
    refused(client.post("/api/boxes", json=[1]), 400, "the body must be a JSON object")
    box = ok(client.post("/api/boxes", json={"name": "X"}), 201)["id"]
    url = f"/api/boxes/{box}"
    assert [b["name"] for b in ok(client.get("/api/boxes?q=x"))] == ["X"]
    assert ok(client.get("/api/boxes?q=nothing")) == []
    assert ok(client.get("/api/boxes/"))[0]["id"] == box
    assert ok(client.get(url))["name"] == "X"
    assert ok(client.put(url, json={"name": "Y"}))["name"] == "Y"
    refused(client.get("/api/boxes/999"), 404, "Box not found")
    refused(client.get("/api/boxes/abc"), 404, "Not found")
    refused(client.post(url, json={}), 405, "Method not allowed")

    cards = f"{url}/cards"
    refused(client.post(cards, json={"collection_ids": "1"}), 400,
            "collection_ids must be a list of copy ids")
    assert ok(client.post(cards, json={"collection_ids": [1, 2]})) == {"ok": True, "count": 2}
    assert sorted(c["id"] for c in ok(client.get(cards))) == [1, 2]
    other = ok(client.post("/api/boxes", json={"name": "Z"}), 201)["id"]
    assert client.post(f"/api/boxes/{other}/cards",
                       json={"collection_ids": [1]}).status_code == 409
    moved = client.post(f"/api/boxes/{other}/cards/move", json={"collection_ids": [1]})
    assert ok(moved) == {"ok": True, "count": 1}
    removed = client.request("DELETE", cards, json={"collection_ids": [2]})
    assert ok(removed) == {"ok": True, "count": 1}
    assert ok(client.delete(url)) == {"ok": True}
    refused(client.delete(url), 404, "Box not found")


def test_views(client):
    refused(client.post("/api/views", json={}), 400, "name is required")
    refused(client.post("/api/views", json={"name": "V"}), 400, "filters_json is required")
    refused(client.post("/api/views", content="{"), 400, "Invalid JSON")
    view = ok(client.post("/api/views", json={"name": "V", "filters_json": {"q": "elf"}}), 201)
    url = f"/api/views/{view['id']}"
    assert view["filters_json"] == '{"q": "elf"}'
    assert [v["name"] for v in ok(client.get("/api/views"))] == ["V"]
    assert ok(client.get(url))["name"] == "V"
    changed = ok(client.put(url, json={"name": "W", "filters_json": {"q": "x"}}))
    assert (changed["name"], changed["filters_json"]) == ("W", '{"q": "x"}')
    refused(client.get("/api/views/999"), 404, "View not found")
    refused(client.put("/api/views/999", json={}), 404, "View not found")
    assert ok(client.delete(url)) == {"ok": True}
    refused(client.delete(url), 404, "View not found")


def test_wishlist(client):
    refused(client.post("/api/wishlist", content="{"), 400, "Invalid JSON")
    refused(client.post("/api/wishlist"), 400, "Invalid JSON")
    refused(client.post("/api/wishlist", json={}), 400, "name is required")
    entry = ok(client.post("/api/wishlist", json={"name": "Test Elves"}))
    url = f"/api/wishlist/{entry['id']}"
    assert entry["source"] == "server"
    refused(client.post("/api/wishlist/bulk", content="{"), 400, "Invalid JSON")
    assert ok(client.post("/api/wishlist/bulk", json={})) == {"added": [], "errors": []}
    bulk = ok(client.post("/api/wishlist/bulk",
                          json={"cards": [{"name": "Forest"}, {"name": "No Such"}]}))
    assert [e["name"] for e in bulk["added"]] == ["Forest"]
    assert [e["name"] for e in bulk["errors"]] == ["No Such"]
    assert len(ok(client.get("/api/wishlist"))) == 2
    assert len(ok(client.get("/api/wishlist?name=elves&limit=1"))) == 1
    assert ok(client.get(url))["name"] == "Test Elves"
    refused(client.get("/api/wishlist/999"), 404, "Not found")
    assert ok(client.put(url, json={"priority": 2}))["priority"] == 2
    refused(client.put(url, json={"priority": "x"}), 400, "priority must be an integer")
    refused(client.put("/api/wishlist/999", json={"priority": 1}), 404, "Not found")
    assert ok(client.post(f"{url}/fulfill")) == {"ok": True}
    refused(client.post("/api/wishlist/999/fulfill"), 404, "Not found")
    assert [e["id"] for e in ok(client.get("/api/wishlist?fulfilled=true"))] == [entry["id"]]
    assert len(ok(client.get("/api/wishlist?fulfilled=false"))) == 1
    assert ok(client.delete(url)) == {"ok": True}
    refused(client.delete(url), 404, "Not found")
