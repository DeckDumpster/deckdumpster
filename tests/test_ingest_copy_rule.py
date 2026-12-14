"""Ingest corrections delete copies only as the one copy rule allows (sp-9vdre3.1).

Reprocess, Refinish and Remove-card, driven through the front door in process, on
an image whose copies were filed by the corner-ingest commit.
"""

import argparse
import contextlib
import json
import sqlite3

import pytest
from starlette.testclient import TestClient

from mtg_collector import mcp_server
from mtg_collector.asgi_app import create_app
from mtg_collector.cli import delete, ingest_requeue
from mtg_collector.db.models import CollectionRepository, OrderRepository
from mtg_collector.db.schema import init_db
from mtg_collector.mcp_tools import copies
from mtg_collector.tenancy import images

ENDPOINTS = ["reset", "refinish", "remove-card"]


@pytest.fixture
def db_path(tmp_path):
    path = str(tmp_path / "c.sqlite")
    conn = sqlite3.connect(path)
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    conn.execute("INSERT INTO cards (oracle_id, name, type_line) VALUES ('o1', 'Card 1', 'Creature')")
    conn.execute(
        "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes)"
        " VALUES ('p1', 'o1', 'tst', '1', 'rare', '[\"nonfoil\", \"foil\"]')")
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def client(db_path, tmp_path, monkeypatch):
    @contextlib.contextmanager
    def open_temp(tenant_id, kind, name):
        photo = tmp_path / name
        photo.write_bytes(name.encode())
        yield photo

    monkeypatch.setattr(images, "open_temp", open_temp)
    monkeypatch.setattr(images, "put", lambda *a, **kw: "etag")
    # A reset is refused to a caller who cannot have the photo recognised again.
    monkeypatch.setenv("MTGC_FAKE_AGENT", "1")
    (tmp_path / "static").mkdir()
    return TestClient(create_app(None, tmp_path / "static", db_path))


def rows(db_path, sql, *params):
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(sql, params).fetchall()


def post(client, path, body):
    r = client.post(path, json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()


def file_photo(client, db_path, name="photo.jpg", copies=1, **commit):
    """An ingest image and its copies, filed by the corner-ingest commit."""
    added = post(client, "/api/corners/commit", {
        "image_key": name, "cards": [{"printing_id": "p1"}] * copies, **commit})["added"]
    ids = [a["entry_id"] for a in added]
    md5 = rows(db_path, "SELECT image_md5 FROM ingest_lineage WHERE collection_id = ?", ids[0])[0][0]
    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        image_id = conn.execute(
            "INSERT INTO ingest_images (filename, stored_name, md5, status, disambiguated,"
            " created_at, updated_at) VALUES (?, ?, ?, 'INGESTED', ?, 'then', 'then')",
            (name, name, md5, json.dumps(["p1"] * copies))).lastrowid
    return image_id, ids


def deck_holding(client, db_path, name="photo.jpg", copies=1):
    deck_id = post(client, "/api/decks", {"name": "D"})["id"]
    return file_photo(client, db_path, name, copies, deck_id=deck_id)


def cube_holding(client, db_path):
    image_id, ids = file_photo(client, db_path)
    cube_id = post(client, "/api/cubes", {"name": "C"})["id"]
    post(client, f"/api/cubes/{cube_id}/hold", {"copy_ids": ids})
    return image_id, ids


def sold(client, db_path):
    image_id, ids = file_photo(client, db_path)
    copies._set_copy_status(mcp_server._Tenant(db_path), {"copy_id": ids[0], "status": "sold"})
    return image_id, ids


def snapshot(db_path):
    return {t: rows(db_path, f"SELECT * FROM {t} ORDER BY rowid")
            for t in ("collection", "ingest_lineage", "ingest_images", "ingest_cache",
                      "deck_cards", "cube_copies", "batches")}


def correct(client, endpoint, image_id):
    return client.post(f"/api/ingest2/{endpoint}", json={"image_id": image_id, "card_idx": 0})


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("arrange,message", [
    (deck_holding, "is reserved by deck 'D'"),
    (cube_holding, "is held by cube 'C'"),
    (sold, "Cannot delete entry with status 'sold'"),
])
def test_a_correction_over_a_copy_that_may_not_go_changes_nothing(
        client, db_path, endpoint, arrange, message):
    image_id, _ = arrange(client, db_path)
    before = snapshot(db_path)

    r = correct(client, endpoint, image_id)

    assert r.status_code == 400 and message in r.json()["error"], r.text
    assert snapshot(db_path) == before


def test_one_held_copy_keeps_the_images_free_copy_too(client, db_path):
    image_id, ids = file_photo(client, db_path, copies=2)
    deck_id = post(client, "/api/decks", {"name": "D"})["id"]
    post(client, f"/api/decks/{deck_id}/cards", {"collection_ids": ids[1:]})
    before = snapshot(db_path)

    r = correct(client, "reset", image_id)

    assert r.status_code == 400 and f"copy {ids[1]} is reserved" in r.json()["error"]
    assert snapshot(db_path) == before


@pytest.mark.parametrize("endpoint,left", [("reset", 0), ("refinish", 0), ("remove-card", 1)])
def test_deleting_batch_filed_copies_gives_their_slots_back(client, db_path, endpoint, left):
    image_id, _ = file_photo(client, db_path, copies=2, batch_uuid="u1")

    r = correct(client, endpoint, image_id)

    assert r.status_code == 200, r.text
    assert rows(db_path, "SELECT COUNT(*) FROM collection") == [(left,)]
    assert rows(db_path, "SELECT card_count FROM batches") == [(left,)]
    assert rows(db_path, "SELECT COUNT(*) FROM ingest_lineage") == [(left,)]


def test_requeue_skips_a_refused_image_and_resets_the_rest(client, db_path, capsys):
    held, held_ids = deck_holding(client, db_path, "photo-held.jpg")
    free, free_ids = file_photo(client, db_path, "photo-free.jpg")
    held_image = rows(db_path, "SELECT * FROM ingest_images WHERE id = ?", held)

    ingest_requeue.run(argparse.Namespace(db_path=db_path, image="photo", errors=False))

    assert f"copy {held_ids[0]} is reserved by deck 'D'" in capsys.readouterr().out
    assert rows(db_path, "SELECT * FROM ingest_images WHERE id = ?", held) == held_image
    assert rows(db_path, "SELECT id FROM collection") == [(held_ids[0],)]
    assert rows(db_path, "SELECT status FROM ingest_images WHERE id = ?", free) == [("READY_FOR_OCR",)]


@pytest.mark.parametrize("receive", [
    lambda conn, copy_id: CollectionRepository(conn).receive_card(copy_id),
    lambda conn, copy_id: OrderRepository(conn).receive_order(1),
], ids=["receive_card", "receive_order"])
def test_a_held_ordered_copy_is_still_received(client, db_path, receive):
    _, ids = deck_holding(client, db_path)
    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("INSERT INTO orders (id, created_at) VALUES (1, 'then')")
        conn.execute("UPDATE collection SET status = 'ordered', order_id = 1")
        receive(conn, ids[0])

    assert rows(db_path, "SELECT status FROM collection") == [("owned",)]
    assert rows(db_path, "SELECT collection_id FROM deck_cards") == [(ids[0],)]


def swap(client, image_id):
    return client.post("/api/ingest2/correct", json={
        "image_id": image_id, "card_idx": 0, "printing_id": "p1", "finish": "foil"})


@pytest.mark.parametrize("arrange,message", [
    (deck_holding, "is reserved by deck 'D'"),
    (cube_holding, "is held by cube 'C'"),
    (sold, "Cannot delete entry with status 'sold'"),
])
def test_correcting_a_card_whose_copy_may_not_go_changes_nothing(client, db_path, arrange, message):
    image_id, _ = arrange(client, db_path)
    before = snapshot(db_path)

    r = swap(client, image_id)

    assert r.status_code == 400 and message in r.json()["error"], r.text
    assert snapshot(db_path) == before


def test_correcting_a_batch_filed_card_gives_the_replaced_copys_slot_back(client, db_path):
    image_id, ids = file_photo(client, db_path, batch_uuid="u1")

    r = swap(client, image_id)

    assert r.status_code == 200, r.text
    assert rows(db_path, "SELECT id, finish FROM collection") == [(r.json()["entry_id"], "foil")]
    assert rows(db_path, "SELECT card_count FROM batches") == [(0,)]


@pytest.mark.parametrize("arrange,message", [
    (deck_holding, "is reserved by deck 'D'"),
    (sold, "Cannot delete entry with status 'sold'"),
])
def test_mtg_delete_refuses_what_the_copy_rule_forbids(client, db_path, capsys, arrange, message):
    _, ids = arrange(client, db_path)
    before = snapshot(db_path)

    with pytest.raises(SystemExit) as exit_:
        delete.run(argparse.Namespace(db_path=db_path, id=ids[0], yes=True))

    assert exit_.value.code == 1
    assert message in capsys.readouterr().out
    assert snapshot(db_path) == before
