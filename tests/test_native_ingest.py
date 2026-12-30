"""Photo intake, imports and batches are native routes."""

import contextlib
import json

import pytest
from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.connection import get_connection, open_connection
from mtg_collector.db.schema import init_db
from mtg_collector.services import fake_agent, ocr
from mtg_collector.tenancy import images
from tests.test_native_decks import _seed

JPEG = b"\xff\xd8 not really a photo"


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "c.sqlite"
    conn = get_connection(str(db))
    init_db(conn)
    conn.close()
    _seed(db)
    conn = open_connection(str(db))
    for row in conn.execute("SELECT printing_id, set_code, collector_number FROM printings").fetchall():
        conn.execute("UPDATE printings SET raw_json = ? WHERE printing_id = ?", (json.dumps({
            "id": row[0], "name": "Test Elves", "set": row[1], "collector_number": row[2],
            "rarity": "rare", "finishes": ["nonfoil"]}), row[0]))
    conn.commit()
    conn.close()
    static = tmp_path / "static"
    static.mkdir()

    held = {}

    def put(tenant_id, kind, name, data, *, create_only=False):
        if create_only and (kind, name) in held:
            raise images.ImageExists(name)
        held[kind, name] = data if isinstance(data, bytes) else data.read_bytes()

    def open_temp(tenant_id, kind, name):
        path = tmp_path / name
        path.write_bytes(held[kind, name])
        return contextlib.nullcontext(path)

    monkeypatch.setattr(images, "put", put)
    monkeypatch.setattr(images, "open_temp", open_temp)
    monkeypatch.setattr(images, "exists", lambda tenant_id, kind, name: (kind, name) in held)
    monkeypatch.setattr(images, "link", lambda tenant_id, kind, name: f"/held/{kind}/{len(name)}")
    monkeypatch.setattr(images, "delete", lambda tenant_id, kind, name: held.pop((kind, name), None))

    fragment = {"text": "Test Elves", "bbox": {"x": 1, "y": 1, "w": 50, "h": 10}, "confidence": 0.9}
    monkeypatch.setenv("MTGC_FAKE_AGENT", "1")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(ocr, "run_ocr_with_boxes", lambda path: [dict(fragment)])
    monkeypatch.setattr(fake_agent, "run_agent", lambda *a, **k: (
        [{"name": "Test Elves", "printing_ids": ["p1"], "fragment_indices": [0]}], [], None))
    monkeypatch.setattr(fake_agent, "read_card_corners", lambda path: (
        [{"set": "tst", "collector_number": "2", "rarity": "R", "foil": False,
          "corner_idx": 0, "box": {}, "raw": {}}], []))
    monkeypatch.setattr(cps, "_ingest_executor", None)

    def legacy_hit(self):
        raise AssertionError(f"legacy handler reached for {self.command} {self.path}")

    for verb in ("do_GET", "do_POST", "do_PUT", "do_DELETE"):
        monkeypatch.setattr(cps.CrackPackHandler, verb, legacy_hit)
    return TestClient(create_app(None, static, str(db)), raise_server_exceptions=False)


def ok(response, status=200):
    assert response.status_code == status, (response.request.url, response.status_code, response.text)
    return response.json()


def refused(response, status, message):
    assert (response.status_code, response.json().get("error")) == (status, message), response.text


def upload(client, name="a.jpg"):
    return ok(client.post("/api/ingest2/upload", files={"file": (name, JPEG)}))


def test_photo_reading(client):
    refused(client.post("/api/ingest2/upload", json={}), 400, "Expected multipart/form-data")
    image = upload(client)["uploaded"][0]["id"]
    assert upload(client) == {"uploaded": [], "collisions": ["a.jpg"]}
    assert ok(client.get("/api/ingest2/counts")) == {"READY_FOR_OCR": 1}
    assert [i["id"] for i in ok(client.get("/api/ingest2/images?status=READY_FOR_OCR"))] == [image]
    assert ok(client.post("/api/ingest2/set-params", json={"image_id": image, "mode": "x"})) == {"ok": True}

    stream = client.get(f"/api/ingest2/process/{image}")
    assert stream.headers["content-type"] == "text/event-stream"
    assert stream.headers["cache-control"] == "no-cache"
    assert "event: matches_ready" in stream.text and stream.text.endswith("event: done\ndata: {}\n\n")
    refused(client.get(f"/api/ingest2/process/{image}"), 400,
            "Image status is READY_FOR_DISAMBIGUATION, not READY_FOR_OCR")
    refused(client.get("/api/ingest2/process/999"), 404, "Image not found")

    detail = ok(client.get(f"/api/ingest2/images/{image}"))
    assert detail["card_names"] == [{"ocr_name": "Test Elves", "claude_name": "Test Elves"}]
    refused(client.get("/api/ingest2/images/999"), 404, "Not found")
    assert ok(client.get(f"/api/ingest2/recent?id={image}"))[0]["total_cards"] == 1
    assert ok(client.get("/api/ingest2/pending-disambiguation"))[0]["image_id"] == image
    assert ok(client.get("/api/ingest2/usage-stats"))["images_with_usage"] == 0

    found = ok(client.post("/api/ingest2/search-card", json={
        "image_id": image, "card_idx": 0, "query": "Test Elves"}))
    assert {c["printing_id"] for c in found["candidates"]} <= {"p1", "p2"}
    refused(client.post("/api/ingest2/search-card", json={}), 400, "Empty query")
    cards = [{"name": "Test Elves", "printing_ids": ["p1"]}]
    assert ok(client.post("/api/ingest2/update-cards", json={
        "image_id": image, "cards": cards}))["card_count"] == 1
    assert ok(client.get(f"/api/ingest2/next-card?image_id={image}"))["auto_confirmed"] == 1
    refused(client.get("/api/ingest2/next-card"), 404, "Image not found")


def test_photo_decisions(client):
    image = upload(client)["uploaded"][0]["id"]
    assert client.get(f"/api/ingest2/process/{image}").status_code == 200
    body = {"image_id": image, "card_idx": 0, "printing_id": "p1"}
    assert ok(client.post("/api/ingest2/confirm", json=body))["ok"]
    assert ok(client.post("/api/ingest2/correct", json={**body, "printing_id": "p2"}))["ok"]
    assert ok(client.post("/api/ingest2/skip", json=body)) == {"ok": True}
    assert ok(client.post("/api/ingest2/confirm", json=body))["ok"]
    assert ok(client.post("/api/ingest2/batch-ingest", json={"image_id": image})) == {"ok": True, "count": 1}
    assert ok(client.post("/api/ingest2/refinish", json=body)) == {"ok": True}
    assert ok(client.post("/api/ingest2/add-card", json={"image_id": image, "printing_id": "p0"}))["card_idx"] == 1
    assert ok(client.post("/api/ingest2/remove-card", json={"image_id": image, "card_idx": 1}))["removed_collection"]
    refused(client.post("/api/ingest2/remove-card", json={"image_id": image, "card_idx": 9}), 400,
            "Invalid card index")
    assert ok(client.post("/api/ingest2/reset", json=body)) == {"ok": True, "processing": True}
    assert ok(client.post("/api/ingest2/delete", json=body)) == {"ok": True}
    refused(client.post("/api/ingest2/delete", json=body), 404, "Image not found")
    refused(client.post("/api/ingest2/confirm", content="{"), 400, "Invalid JSON")
    assert client.post("/api/ingest2/confirm").status_code == 500


def test_stored_images(client):
    upload(client, "my photo.jpg")
    held = client.get("/api/ingest/image/my%20photo.jpg", follow_redirects=False)
    assert (held.status_code, held.headers["location"]) == (302, "/held/ingest/12")
    assert held.headers["cache-control"] == cps.CACHE_IMAGE_REDIRECT
    refused(client.get("/api/ingest/image/other.jpg"), 404, "Not found")
    refused(client.get("/api/ingest/image/a%2Fb.jpg"), 404, "Not found")
    refused(client.get("/api/source-image/other.jpg"), 404, "Not found")


def test_corners_and_batches(client):
    refused(client.post("/api/corners/detect", json={}), 400, "Expected multipart/form-data")
    read = ok(client.post("/api/corners/detect", files={"file": ("c.jpg", JPEG)}))
    assert [c["printing_id"] for c in read["cards"]] == ["p1"]
    refused(client.post("/api/corners/commit", json={}), 400, "No cards to commit")
    batch = ok(client.post("/api/corners/commit", json={
        "cards": read["cards"], "image_key": read["image_key"], "batch_uuid": "u"}))["batch_id"]

    for prefix in ("/api/batches", "/api/corner-batches"):
        assert [b["id"] for b in ok(client.get(prefix))] == [batch]
        cards = ok(client.get(f"{prefix}/{batch}/cards"))
        assert len(cards["cards"]) == 1 and len(cards["photos"]) == 1
        refused(client.post(f"{prefix}/{batch}/assign-deck", json={}), 400, "deck_id required")
    assert ok(client.get("/api/batches?type=order")) == []
    photo = ok(client.get(f"/api/batches/{batch}/cards"))["photos"][0]
    assert client.get(f"/api/source-image/{photo}", follow_redirects=False).status_code == 302
    assert ok(client.post(f"/api/batches/{batch}/update", json={"name": "N"})) == {"ok": True, "updated": True}
    assert ok(client.delete(f"/api/batches/{batch}"))
    refused(client.get(f"/api/batches/{batch}/cards"), 404, "Batch not found")
    refused(client.delete(f"/api/batches/{batch}"), 404, "Batch not found")


def test_typed_ids_and_csv(client):
    typed = ok(client.post("/api/ingest-ids/resolve", json={
        "entries": [{"set_code": "tst", "collector_number": "2"}]}))
    assert ok(client.post("/api/ingest-ids/commit", json={"cards": typed["resolved"]}))["added"] == 1
    refused(client.post("/api/ingest-ids/resolve", json={}), 400, "No entries provided")

    refused(client.post("/api/import/parse", json={}), 400, "No CSV text provided")
    parsed = ok(client.post("/api/import/parse", json={"text": "1 Test Elves (TST) 2", "format": "decklist"}))
    lines = ok(client.post("/api/import/resolve", json=parsed))["resolved"]
    assert ok(client.post("/api/import/commit", json={
        "format": parsed["format"], "cards": lines}))["cards_added"] == 1
    refused(client.post("/api/import/resolve", json={}), 400, "Missing format or rows")
    refused(client.post("/api/import/commit", json={}), 400, "Missing format or cards")
