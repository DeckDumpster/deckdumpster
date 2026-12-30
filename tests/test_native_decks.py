"""Decks, deck groups, the deck builder, precons, jumpstart and cubes are native routes."""

import json

import pytest
from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.connection import get_connection, open_connection
from mtg_collector.db.schema import init_db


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


def _seed(db):
    """A commander (p0), two Elves printings (p1, p2), the two lands jumpstart adds, four owned copies and one precon."""
    conn = open_connection(str(db))
    conn.execute("INSERT INTO sets (set_code, set_name, released_at, digital, set_type)"
                 " VALUES ('tst', 'Test Set', '2025-01-01', 0, 'expansion')")
    for oid, name, type_line, colors in (
            ("o0", "Test Queen", "Legendary Creature — Elf", '["G"]'),
            ("o1", "Test Elves", "Creature — Elf", '["G"]'),
            ("o2", "Forest", "Basic Land — Forest", "[]"),
            ("o3", "Thriving Grove", "Land", "[]")):
        conn.execute(
            "INSERT INTO cards (oracle_id, name, type_line, mana_cost, cmc, colors, color_identity)"
            " VALUES (?, ?, ?, '{G}', 1, ?, ?)", (oid, name, type_line, colors, colors))
    for pid, oid, number in (("p0", "o0", "1"), ("p1", "o1", "2"), ("p2", "o1", "3"), ("p3", "o2", "4"), ("p4", "o3", "5")):
        conn.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes)"
            " VALUES (?, ?, 'tst', ?, 'rare', '[\"nonfoil\"]')", (pid, oid, number))
    for pid in ("p0", "p1", "p1", "p2"):
        conn.execute(
            "INSERT INTO collection (printing_id, status, finish, condition, acquired_at, source)"
            " VALUES (?, 'owned', 'nonfoil', 'Near Mint', '2025-01-01', 'manual')", (pid,))
    conn.execute("INSERT INTO mtgjson_uuid_map (uuid, set_code, collector_number) VALUES ('u1', 'tst', '2')")
    conn.execute(
        "INSERT INTO mtgjson_decks (set_code, name, base_name, type, main_count, release_date, deck_data)"
        " VALUES ('tst', 'Elf Box', 'Elf Box', 'Theme Deck', 3, '2025-01-01', ?)",
        (json.dumps({"mainBoard": [{"uuid": "u1", "count": 2}, {"uuid": "nope", "count": 1}]}),))
    conn.commit()
    conn.close()


def ok(response, status=200):
    assert response.status_code == status, (response.request.url, response.status_code, response.text)
    return response.json()


def refused(response, status, message):
    assert (response.status_code, response.json().get("error")) == (status, message), response.text


def test_deck_crud(client):
    refused(client.post("/api/decks", json={}), 400, "name is required")
    deck = ok(client.post("/api/decks", json={"name": "D", "format": "modern"}), 201)
    url = f"/api/decks/{deck['id']}"
    assert [d["name"] for d in ok(client.get("/api/decks"))] == ["D"]
    assert ok(client.get("/api/decks?q=nothing")) == []
    assert ok(client.get(url))["name"] == "D"
    assert ok(client.put(url, json={"name": "E", "state": "constructed"}))["name"] == "E"
    refused(client.get("/api/decks/by-origin"), 400, "set_code and theme are required")
    assert ok(client.get("/api/decks/by-origin?set_code=tst&theme=x&variation=1")) is None
    assert ok(client.delete(url)) == {"ok": True}
    for answer in (client.get(url), client.put(url, json={}), client.delete(url)):
        refused(answer, 404, "Deck not found")


def test_deck_copies(client):
    a = ok(client.post("/api/decks", json={"name": "A", "state": "constructed"}), 201)["id"]
    b = ok(client.post("/api/decks", json={"name": "B", "state": "constructed"}), 201)["id"]
    url = f"/api/decks/{a}"
    refused(client.post(f"{url}/cards", json={}), 400, "collection_ids is required")
    assert ok(client.post(f"{url}/cards", json={"collection_ids": [2]})) == {"ok": True, "count": 1}
    cards = ok(client.get(f"{url}/cards?zone=mainboard"))
    assert [(c["id"], c["layout"]) for c in cards] == [(2, "normal")]
    assert ok(client.post(f"{url}/cards/swap", json={"out_copy_id": 2, "in_copy_id": 3})) == {"ok": True}
    refused(client.post(f"{url}/cards/swap", json={}), 400, "out_copy_id and in_copy_id are required")
    assert ok(client.post(f"/api/decks/{b}/cards/move", json={"collection_ids": [3]}))["count"] == 1
    refused(client.post(f"{url}/cards/move", json={}), 400, "collection_ids is required")
    ok(client.post(f"{url}/reassemble", json={"collection_ids": [3]}))
    refused(client.post(f"{url}/reassemble", json={}), 400, "collection_ids is required")
    assert ok(client.post(f"{url}/cards/by-name", json={"name": "Test Elves"}))["ok"]
    refused(client.post(f"{url}/cards/by-name", json={"name": " "}), 400, "name is required")
    moved = ok(client.post(f"{url}/lines/move",
                           json={"printing_id": "p1", "from_zone": "mainboard", "zone": "sideboard"}))
    assert moved["ok"]
    assert client.post(f"{url}/lines/move", json={}).status_code == 400
    assert client.post(f"{url}/cards/quantity",
                       json={"printing_id": "p2", "zone": "mainboard", "delta": 1}).status_code in (200, 409)
    refused(client.post(f"{url}/cards/quantity", json={}), 400, "printing_id and delta (+1/-1) required")
    refused(client.request("DELETE", f"{url}/cards", json={}), 400, "collection_ids is required")
    ok(client.request("DELETE", f"{url}/cards", json={"collection_ids": [3]}))
    assert ok(client.post(f"{url}/release"))["deck"]["id"] == a
    ok(client.get(f"{url}/validate"))
    for answer in (client.get("/api/decks/999/validate"), client.post("/api/decks/999/release")):
        refused(answer, 404, "Deck not found")


def test_deck_lists(client):
    deck = ok(client.post("/api/decks", json={"name": "L"}), 201)["id"]
    url = f"/api/decks/{deck}"
    refused(client.post(f"{url}/acquire"), 400, "Deck has no expected cards")
    assert ok(client.post(f"{url}/expected", json={"decklist": "1 Test Elves (TST) 2"}))["count"] == 1
    assert client.post(f"{url}/expected", json={"decklist": "1 Nope (TST) 9"}).json()["details"]
    refused(client.post(f"{url}/expected", json={}), 400, "Provide 'cards' or 'decklist'")
    assert ok(client.post(f"{url}/expected", json={"cards": [
        {"printing_id": "p1", "zone": "mainboard", "quantity": 1}]}))["count"] == 1
    refused(client.post(f"{url}/expected-cards/add", json={}), 400, "printing_ids is required")
    ok(client.post(f"{url}/expected-cards/add", json={"printing_ids": ["p0"], "zone": "commander"}))
    refused(client.post(f"{url}/expected-cards/swap", json={}), 400,
            "old_printing_id and new_printing_id required")
    refused(client.post(f"{url}/expected-cards/swap",
                        json={"old_printing_id": "p1", "new_printing_id": "p0"}), 400,
            "Printings must be the same card")
    assert ok(client.post(f"{url}/expected-cards/swap",
                          json={"old_printing_id": "p1", "new_printing_id": "p2"})) == {"ok": True}
    refused(client.post(f"{url}/expected-cards/remove", json={}), 400, "printing_id or oracle_id is required")
    assert ok(client.post(f"{url}/expected-cards/remove", json={"oracle_id": "o0", "zone": "commander"}))["removed"] == 1
    assert {c["printing_id"] for c in ok(client.get(f"{url}/expected"))} == {"p2"}
    ok(client.get(f"{url}/completeness"))
    assert ok(client.get(f"{url}/acquire")) == {"previous": []}
    assert ok(client.post(f"{url}/acquire"))["cards_added"] == 1
    # The body of a materialize is optional.
    ok(client.post(f"{url}/materialize"))
    refused(client.post(f"{url}/materialize", json={"leave": []}), 400, "Deck is already constructed")
    refused(client.get("/api/decks/999/completeness"), 404, "Deck not found")
    refused(client.get("/api/decks/999/acquire"), 404, "Deck not found")


def test_deck_groups(client):
    group = ok(client.post("/api/deck-groups", json={"name": "G"}), 201)
    url = f"/api/deck-groups/{group['id']}"
    assert [g["name"] for g in ok(client.get("/api/deck-groups"))] == ["G"]
    assert ok(client.get(url))["decks"] == []
    assert ok(client.put(url, json={"name": "H"}))["name"] == "H"
    assert ok(client.post(f"{url}/release", json={}))["released"] == 0
    refused(client.get(f"{url}/release"), 405, "Method not allowed")
    refused(client.delete(url), 400, "decks=ungroup|delete_decks is required")
    ok(client.delete(f"{url}?decks=ungroup"))
    refused(client.get(url), 404, "Deck group not found")
    refused(client.get("/api/deck-groups/abc"), 404, "Not found")


def test_deck_builder(client):
    refused(client.post("/api/deck-builder", json={}), 400, "commander_oracle_id is required")
    refused(client.post("/api/deck-builder", json={"commander_oracle_id": "x"}), 404, "Commander not found")
    deck = ok(client.post("/api/deck-builder", json={"commander_oracle_id": "o0"}), 201)["deck_id"]
    url = f"/api/deck-builder/{deck}"
    assert [c["name"] for c in ok(client.get("/api/deck-builder/commanders?q=Queen"))] == ["Test Queen"]
    ok(client.get("/api/deck-builder/commanders/browse?colors=G"))
    assert ok(client.get(url))["commander"]["name"] == "Test Queen"
    assert ok(client.get(f"{url}/search?q=x")) == []
    assert ok(client.get(f"{url}/search?q=Elves"))
    ok(client.get(f"{url}/build"))
    ok(client.get(f"{url}/owned?q=Elves"))
    ok(client.get(f"{url}/mana-analysis"))
    refused(client.post(f"{url}/cards", json={}), 400, "collection_id or printing_id is required")
    ok(client.post(f"{url}/cards", json={"collection_id": 2}))
    ok(client.put(f"{url}/category", json={"oracle_id": "o1", "category": "Ramp"}))
    refused(client.put(f"{url}/category", json={"x": 1}), 400, "oracle_id is required")
    ok(client.put(f"{url}/plan", json={"plan": "attack"}))
    refused(client.post(f"{url}/sql-search", json={"x": 1}), 400, "where_clause is required")
    assert client.post(f"{url}/sql-search", json={"where_clause": "c.cmc < 3"}).status_code == 200
    assert client.post(f"{url}/add-basics", json={"x": 1}).status_code == 400
    assert client.put(f"{url}/basics", json={"Forest": 0}).status_code == 200
    ok(client.post(f"{url}/bling", json={"dry_run": True}))
    assert ok(client.request("DELETE", f"{url}/cards", json={"oracle_id": "o1"}))["ok"]
    assert ok(client.request("DELETE", f"{url}/cards", json={"collection_id": 2}))["removed"] == 0
    refused(client.request("DELETE", f"{url}/cards", json={"x": 1}), 400, "collection_id is required")
    refused(client.get("/api/deck-builder/999"), 404, "Deck not found")


def test_precons(client):
    assert ok(client.get("/api/precons/sets")) == [{"set_code": "tst", "set_name": "Test Set", "deck_count": 1}]
    assert ok(client.get("/api/precons/sets?kind=jumpstart")) == []
    refused(client.get("/api/precons/decks"), 400, "set_code is required")
    assert [d["name"] for d in ok(client.get("/api/precons/decks?set_code=TST"))] == ["Elf Box"]
    assert ok(client.get("/api/precons/decks?set_code=tst&kind=jumpstart")) == []
    refused(client.post("/api/precons/import", json={}), 400, "set_code and deck_name are required")
    refused(client.post("/api/precons/import", json={"set_code": "tst", "deck_name": "No"}), 404,
            "No MTGJSON deck 'No' in set tst")
    made = ok(client.post("/api/precons/import", json={"set_code": "tst", "deck_name": "Elf Box"}), 201)
    assert (made["deck"]["name"], made["expected_count"], len(made["unresolved"])) == ("Elf Box (Test Set)", 1, 1)


def test_jumpstart(client):
    ok(client.post("/api/jumpstart/find-card", json={"color": "G"}))
    refused(client.post("/api/jumpstart/printings-by-name", json={"x": 1}), 400, "names array is required")
    ok(client.post("/api/jumpstart/printings-by-name", json={"names": ["Test Elves"]}))
    refused(client.post("/api/jumpstart/sql-search", json={"x": 1}), 400, "where_clause is required")
    refused(client.post("/api/jumpstart/sql-search", json={"where_clause": "1; x"}), 400,
            "Semicolons are not allowed in WHERE clauses.")
    refused(client.post("/api/jumpstart/sql-search", json={"where_clause": "PRAGMA"}), 400,
            "Only read-only WHERE clauses are allowed.")
    assert client.post("/api/jumpstart/sql-search", json={"where_clause": "nope"}).status_code == 400
    assert [r["name"] for r in ok(client.post("/api/jumpstart/sql-search", json={"where_clause": "c.cmc = 1"}))]
    made = ok(client.post("/api/jumpstart/insert-deck",
                          json={"color": "G", "theme": "Elves", "cards": ["Test Elves"]}), 201)
    assert made["name"] == "Elves (Jumpstart)"


def test_cubes(client):
    made = ok(client.post("/api/cubes", json={"name": "C"}), 201)
    url = f"/api/cubes/{made['id']}"
    assert ok(client.get("/api/cubes?q=C"))[0]["name"] == "C"
    assert ok(client.put(url, json={"name": "D"}))["name"] == "D"
    ok(client.put(f"{url}/list", json={"lines": []}))
    ok(client.post(f"{url}/paste", json={"decklist": "1 Test Elves"}))
    assert client.post(f"{url}/paste", json={"decklist": "1 Nope"}).json()["details"]
    refused(client.post(f"{url}/build", json={"x": 1}), 400, "set_code is required")
    assert ok(client.put(f"{url}/lines/o1", json={"qty": 2}))["printings"]
    ok(client.post(f"{url}/hold", json={"copy_ids": [2]}))
    refused(client.post(f"{url}/swap", json={"x": 1}), 400, "swaps must be a list of one or more {out, in}")
    ok(client.post(f"{url}/release", json={"copy_ids": [2]}))
    for action in ("add-packs", "remove-packs"):
        refused(client.post(f"{url}/{action}", json={"x": 1}), 400, "deck_ids must be a list of deck ids")
    refused(client.get(f"{url}/nope"), 404, "Not found")
    refused(client.post(url, json={"x": 1}), 405, "Method not allowed")
    refused(client.delete(url), 400, "packs=detach|delete is required")
    assert ok(client.delete(f"{url}?packs=detach")) == {"deleted": made["id"]}
    refused(client.get(url), 404, "Cube not found")


@pytest.mark.parametrize("method, path", [
    ("POST", "/api/decks"), ("PUT", "/api/decks/1"), ("POST", "/api/cubes"), ("POST", "/api/deck-groups"),
])
def test_a_body_that_is_not_json_is_a_400_and_no_body_is_a_500(client, method, path):
    refused(client.request(method, path, content=b"{x"), 400, "Invalid JSON")
    assert client.request(method, path).status_code == 500
    assert client.request(method, path, content=b"null").status_code == 500


def test_answers_carry_the_api_caching(client):
    first = client.get("/api/decks")
    assert first.headers["cache-control"] == "private, no-cache"
    assert client.get("/api/decks", headers={"If-None-Match": first.headers["etag"]}).status_code == 304
