"""Sealed products, booster products and orders are native routes."""

import pytest
from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.connection import get_connection, open_connection
from mtg_collector.db.schema import init_db
from tests.test_native_decks import _seed


class Boosters:
    def list_products(self, set_code):
        return ["play", set_code]


def _app(tmp_path, generator):
    db = tmp_path / "c.sqlite"
    conn = get_connection(str(db))
    init_db(conn)
    conn.close()
    _seed(db)
    conn = open_connection(str(db))
    conn.execute(
        "INSERT INTO sealed_products (uuid, name, set_code, category, tcgplayer_product_id,"
        " imported_at) VALUES ('box', 'Test Box', 'tst', 'booster_box', '529964', '2025-01-01')")
    conn.execute(
        "INSERT INTO sealed_product_cards (sealed_product_uuid, mtgjson_uuid, quantity,"
        " source_type) VALUES ('box', 'u1', 2, 'card')")
    conn.execute(
        "INSERT INTO sealed_prices (tcgplayer_product_id, market_price, observed_at)"
        " VALUES ('529964', 9.5, '2026-12-01')")
    conn.commit()
    conn.close()
    static = tmp_path / "static"
    static.mkdir()
    return TestClient(create_app(generator, static, str(db)), raise_server_exceptions=False)


@pytest.fixture
def client(tmp_path, monkeypatch):
    def legacy_hit(self):
        raise AssertionError(f"legacy handler reached for {self.command} {self.path}")

    for verb in ("do_GET", "do_POST", "do_PUT", "do_DELETE"):
        monkeypatch.setattr(cps.CrackPackHandler, verb, legacy_hit)
    return _app(tmp_path, Boosters())


def ok(response, status=200):
    assert response.status_code == status, (response.request.url, response.status_code, response.text)
    return response.json()


def refused(response, status, message):
    assert (response.status_code, response.json().get("error")) == (status, message), response.text


def test_booster_products(client, tmp_path_factory):
    assert ok(client.get("/api/products?set=tst")) == ["play", "tst"]
    refused(client.get("/api/products"), 400, "Missing 'set' parameter")
    bare = _app(tmp_path_factory.mktemp("bare"), None)
    refused(bare.get("/api/products?set=tst"), 503,
            "AllPrintings.json not loaded — run: mtg data fetch")


def test_sealed_reference(client):
    (found,) = ok(client.get("/api/sealed/products?q=box"))
    assert (found["uuid"], found["has_contents"]) == ("box", True)
    assert ok(client.get("/api/sealed/products?set_code=tst"))[0]["uuid"] == "box"
    assert ok(client.get("/api/sealed/products")) == []
    assert ok(client.get("/api/sealed/products/sets"))[0]["set_code"] == "tst"
    assert ok(client.get("/api/sealed/products/box"))["name"] == "Test Box"
    assert ok(client.get("/api/sealed/products/box/contents"))["total_cards"] == 2
    refused(client.get("/api/sealed/products/no"), 404, "Sealed product 'no' not found")
    assert ok(client.get("/api/sealed/prices/529964"))[0]["market_price"] == 9.5
    assert ok(client.get("/api/sealed/prices/0")) == []
    assert ok(client.get("/api/sealed/prices-status")) == {
        "available": True, "last_date": "2026-12-01", "product_count": 1}
    for body in ({"product_id": "529964"}, {"url": "https://www.tcgplayer.com/product/529964/x"}):
        assert ok(client.post("/api/sealed/from-tcgplayer", json=body))["set_name"] == "Test Set"
    refused(client.post("/api/sealed/from-tcgplayer", json={}), 400, "Could not extract product ID")
    refused(client.post("/api/sealed/from-tcgplayer", json={"product_id": "1"}), 404,
            "No sealed product with TCGPlayer ID 1")


def test_sealed_collection(client):
    def add(**fields):
        return ok(client.post("/api/sealed/collection",
                              json={"sealed_product_uuid": "box", **fields}))["id"]

    entry = add(quantity=3)
    assert ok(client.put(f"/api/sealed/collection/{entry}", json={"notes": "n"})) == {"ok": True}
    assert [e["notes"] for e in ok(client.get("/api/sealed/collection?status=owned"))] == ["n"]
    assert ok(client.get("/api/sealed/collection/stats"))["total_quantity"] == 3
    refused(client.put("/api/sealed/collection/999", json={}), 404, "Not found")

    dispose = f"/api/sealed/collection/{entry}/dispose"
    refused(client.post(dispose, json={}), 400, "new_status required")
    assert ok(client.post(dispose, json={"new_status": "sold", "quantity": "1"})) == {"ok": True}
    refused(client.post("/api/sealed/collection/999/dispose", json={"new_status": "sold"}), 400,
            "Sealed collection entry 999 not found")
    bulk = "/api/sealed/collection/bulk-dispose"
    refused(client.post(bulk, json={}), 400, "ids array required")
    refused(client.post(bulk, json={"ids": [entry]}), 400, "new_status required")
    assert ok(client.post(bulk, json={"ids": [entry, 999], "new_status": "gifted"})) == {
        "disposed": 1, "skipped": 1, "disposed_ids": [entry], "skipped_ids": [999]}

    assert ok(client.post("/api/sealed/open", json={"sealed_product_uuid": "box"}))["cards_added"] == 2
    refused(client.post("/api/sealed/open", json={}), 400, "sealed_product_uuid required")
    assert client.post("/api/sealed/jumpstart-crack", json={}).status_code == 400

    other = add()
    refused(client.delete(f"/api/sealed/collection/{other}"), 400, "Must pass ?confirm=true")
    assert ok(client.delete(f"/api/sealed/collection/{other}?confirm=true")) == {"ok": True}
    refused(client.delete(f"/api/sealed/collection/{other}?confirm=true"), 404, "Not found")
    refused(client.post("/api/sealed/collection", content="{"), 400, "Invalid JSON")
    assert client.post("/api/sealed/collection").status_code == 500


def test_orders(client):
    made = ok(client.post("/api/orders", json={
        "seller_name": "S", "order_number": "A-1", "lines": "1 Test Elves (TST) 2 1.50"}))
    (listed,) = ok(client.get("/api/orders?source=&order_numbers=A-1&pending=true"))
    order_id = listed["id"]
    assert made and listed["ordered_count"] == 1
    refused(client.get("/api/orders?since=x"), 400, "since must be an ISO date, YYYY-MM-DD")
    url = f"/api/orders/{order_id}"
    assert ok(client.get(url))["seller_name"] == "S"
    refused(client.get("/api/orders/999"), 404, "Not found")
    assert ok(client.put(url, json={"notes": "late"})) == {"ok": True}
    refused(client.put("/api/orders/999", json={"notes": "x"}), 404, "Not found")

    refused(client.post(f"{url}/add-card", json={}), 400, "printing_id is required")
    refused(client.post("/api/orders/999/add-card", json={"printing_id": "p1"}), 404,
            "order not found")
    added = ok(client.post(f"{url}/add-card", json={"printing_id": "p1"}))["id"]
    cards = ok(client.get(f"{url}/cards"))
    assert len(cards) == 2
    refused(client.delete(url), 409,
            f"order {order_id} has 2 copies still ordered; receive or delete them first")
    assert ok(client.post(f"{url}/receive", json={"card_ids": [added]})) == {"received": 1}
    # A body that is not JSON is refused only after the rest has been received.
    refused(client.post(f"{url}/receive", content="{"), 400, "Invalid JSON")
    assert ok(client.post(f"{url}/receive")) == {"received": 0}
    assert ok(client.delete(url)) == {"deleted": order_id}
    refused(client.delete(url), 404, "order not found")


def test_order_import(client):
    assert ok(client.post("/api/order/parse", json={"text": "", "format": "auto"})) == []
    assert ok(client.post("/api/order/resolve", json={"orders": []})) is not None
    assert client.post("/api/order/commit", json={"orders": []}).status_code in (200, 400)
    for path in ("parse", "resolve", "commit"):
        refused(client.post(f"/api/order/{path}", content="{"), 400, "Invalid JSON")
