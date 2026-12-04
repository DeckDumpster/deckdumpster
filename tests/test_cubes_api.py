"""/api/cubes: create, read, list, update and delete, through the handler's own route."""

import sqlite3
import tempfile
from os import unlink

import pytest

from mtg_collector.db.schema import init_db
from tests.legacy_handler import bare_handler


@pytest.fixture
def db_path():
    path = tempfile.mkstemp(suffix=".sqlite")[1]
    conn = sqlite3.connect(path)
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    conn.execute("INSERT INTO cards (oracle_id, name, type_line) VALUES ('o1', 'Card 1', 'Creature')")
    conn.execute(
        "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes)"
        " VALUES ('p1', 'o1', 'tst', '1', 'rare', '[\"nonfoil\"]')")
    conn.commit()
    conn.close()
    yield path
    unlink(path)


def call(db_path, method, path, body=None):
    handler = bare_handler()
    handler.db_path = db_path
    out = []
    handler._send_json = lambda obj, status=200: out.append((status, obj))
    handler._read_json_body = lambda: body
    handler._cubes_route(method, path)
    return out[-1]


def test_cube_crud_over_the_api(db_path):
    status, made = call(db_path, "POST", "/api/cubes", {"name": "C", "description": "d"})
    assert (status, made["name"], made["lines"]) == (201, "C", [])
    cid = made["id"]
    assert call(db_path, "GET", "/api/cubes")[1][0]["id"] == cid
    status, cube = call(db_path, "PUT", f"/api/cubes/{cid}/list",
                        {"lines": [{"oracle_id": "o1", "qty": 2, "printing_id": "p1"}]})
    assert (status, cube["lines"][0]["name"], cube["lines"][0]["qty"]) == (200, "Card 1", 2)
    status, cube = call(db_path, "PUT", f"/api/cubes/{cid}/lines/o1", {"qty": 0})
    assert (status, cube["lines"], len(cube["changes"])) == (200, [], 2)
    status, cube = call(db_path, "POST", f"/api/cubes/{cid}/build",
                        {"set_code": "tst", "no_basics": True,
                         "qty": {"common": 1, "uncommon": 1, "rare": 3, "mythic": 1}})
    assert cube["lines"][0]["qty"] == 3 and cube["source_rule"]["set_code"] == "tst"
    status, cube = call(db_path, "PUT", f"/api/cubes/{cid}", {"name": "Renamed"})
    assert (status, cube["name"], cube["description"]) == (200, "Renamed", "d")
    assert call(db_path, "GET", f"/api/cubes/{cid}")[1]["name"] == "Renamed"
    assert call(db_path, "DELETE", f"/api/cubes/{cid}") == (200, {"deleted": cid})
    assert call(db_path, "GET", f"/api/cubes/{cid}")[0] == 404
    assert call(db_path, "GET", "/api/cubes")[1] == []


@pytest.mark.parametrize("body,message", [
    ({"name": ""}, "name is required"),
    ({"name": "Dup"}, "already exists"),
])
def test_a_refused_cube_create_is_a_400(db_path, body, message):
    call(db_path, "POST", "/api/cubes", {"name": "Dup"})
    status, out = call(db_path, "POST", "/api/cubes", body)
    assert status == 400 and message in out["error"]
    assert len(call(db_path, "GET", "/api/cubes")[1]) == 1
