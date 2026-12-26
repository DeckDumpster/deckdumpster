"""/api/cubes: create, read, list, update and delete, through the handler's own route."""

import json
import sqlite3
import tempfile
from os import unlink
from urllib.parse import parse_qs

import pytest

from mtg_collector.cli.crack_pack_server import card_detail
from mtg_collector.db.collector_number import number_sortable
from mtg_collector.db.schema import init_db
from tests.legacy_handler import bare_handler
from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)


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
    path, _, query = path.partition("?")
    handler._cubes_route(method, path, parse_qs(query))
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
    assert call(db_path, "DELETE", f"/api/cubes/{cid}?packs=detach") == (200, {"deleted": cid})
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


def _snapshot(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return [conn.execute(f"SELECT * FROM {t}").fetchall()
                for t in ("cubes", "cube_lines", "cube_changes")]
    finally:
        conn.close()


@pytest.mark.parametrize("method,path,body,status,message", [
    ("PUT", "/list", {"lines": [{"oracle_id": "o1", "qty": 1}, {"oracle_id": "o1", "qty": 2}]},
     400, "appears twice"),
    ("PUT", "/list", {"lines": [{"oracle_id": "nope", "qty": 1}]}, 400, "unknown card"),
    ("PUT", "/list", {"lines": ["o1"]}, 400, "each line must be an object"),
    ("PUT", "/lines/o1", {"qty": 1, "printing_id": "nope"}, 400, "unknown printing"),
    ("POST", "/build", {"set_code": "nope", "no_basics": True,
                        "qty": {"common": 1, "uncommon": 1, "rare": 1, "mythic": 1}},
     400, "unknown set"),
    ("PUT", "", {"name": "Other"}, 400, "already exists"),
    ("PUT", "", {"colour": "red"}, 400, "unknown key"),
    ("PUT", "", ["not", "an", "object"], 400, "JSON object"),
])
def test_a_refused_cube_call_over_the_api_changes_nothing(db_path, method, path, body,
                                                          status, message):
    call(db_path, "POST", "/api/cubes", {"name": "Other"})
    cid = call(db_path, "POST", "/api/cubes", {"name": "Mine"})[1]["id"]
    call(db_path, "PUT", f"/api/cubes/{cid}/lines/o1", {"qty": 1})
    before = _snapshot(db_path)
    got, out = call(db_path, method, f"/api/cubes/{cid}{path}", body)
    assert got == status and message in out["error"]
    assert _snapshot(db_path) == before


@pytest.mark.parametrize("path", ["/list", "/build", "/lines/o1"])
def test_a_list_call_on_an_unknown_cube_is_a_404(db_path, path):
    assert call(db_path, "PUT" if path != "/build" else "POST", f"/api/cubes/99{path}",
                {"lines": [], "qty": 1})[0] == 404


def test_deleting_a_cube_removes_its_list_and_log_without_foreign_keys(db_path):
    cid = call(db_path, "POST", "/api/cubes", {"name": "Gone"})[1]["id"]
    call(db_path, "PUT", f"/api/cubes/{cid}/lines/o1", {"qty": 1})
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = OFF")
    from mtg_collector.db.models import CubeRepository
    assert CubeRepository(conn).delete(cid, "detach")
    conn.commit()
    conn.close()
    assert _snapshot(db_path) == [[], [], []]


def test_a_description_given_empty_is_cleared(db_path):
    cid = call(db_path, "POST", "/api/cubes", {"name": "C", "description": "d"})[1]["id"]
    assert call(db_path, "PUT", f"/api/cubes/{cid}", {"description": ""})[1]["description"] is None


def test_a_storage_location_is_set_kept_and_cleared_over_the_api(db_path):
    status, made = call(db_path, "POST", "/api/cubes", {"name": "C"})
    cid = made["id"]
    assert made["storage_location"] is None
    status, cube = call(db_path, "PUT", f"/api/cubes/{cid}", {"storage_location": "shelf 2"})
    assert (status, cube.get("storage_location")) == (200, "shelf 2"), cube
    assert call(db_path, "GET", f"/api/cubes/{cid}")[1]["storage_location"] == "shelf 2"
    assert call(db_path, "GET", "/api/cubes")[1][0]["storage_location"] == "shelf 2"
    assert call(db_path, "PUT", f"/api/cubes/{cid}", {"name": "D"})[1]["storage_location"] == "shelf 2"
    assert call(db_path, "PUT", f"/api/cubes/{cid}", {"storage_location": ""})[1]["storage_location"] is None
    call(db_path, "PUT", f"/api/cubes/{cid}", {"storage_location": "shelf 2"})
    assert call(db_path, "PUT", f"/api/cubes/{cid}", {"storage_location": None})[1]["storage_location"] is None


def test_a_cube_can_be_made_with_a_storage_location(db_path):
    status, made = call(db_path, "POST", "/api/cubes", {"name": "C", "storage_location": "closet"})
    assert (status, made["storage_location"]) == (201, "closet")
    status, made = call(db_path, "POST", "/api/cubes", {"name": "E", "storage_location": ""})
    assert (status, made["storage_location"]) == (201, None)


def test_the_v62_migration_gives_a_v61_database_cube_locations_and_leaves_cubes_alone(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("ALTER TABLE cubes DROP COLUMN storage_location")
    conn.execute("INSERT INTO cubes (name, description, created_at, updated_at) "
                 "VALUES ('c', 'd', 'x', 'y')")
    before = conn.execute("SELECT * FROM cubes").fetchall()
    conn.execute("DELETE FROM schema_version")
    conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (61, 'x')")
    conn.commit()
    from mtg_collector.db.schema import SCHEMA_VERSION, get_current_version
    init_db(conn)
    assert get_current_version(conn) == SCHEMA_VERSION
    assert "storage_location" in [r[1] for r in conn.execute("PRAGMA table_info(cubes)")]
    assert conn.execute("SELECT * FROM cubes").fetchall() == [before[0] + (None,)]
    conn.close()


def test_the_v59_migration_adds_the_cube_tables_to_a_v58_database(db_path):
    conn = sqlite3.connect(db_path)
    for table in ("cube_changes", "cube_lines", "cubes"):
        conn.execute(f"DROP TABLE {table}")
    conn.execute("DELETE FROM schema_version")
    conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (58, 'x')")
    conn.commit()
    from mtg_collector.db.schema import SCHEMA_VERSION, get_current_version
    assert get_current_version(conn) == 58
    init_db(conn)
    assert get_current_version(conn) == SCHEMA_VERSION
    conn.execute("INSERT INTO cubes (name, created_at, updated_at) VALUES ('c', 'x', 'x')")
    conn.close()


def test_a_cube_holds_and_releases_copies_over_the_api_all_or_nothing(db_path):
    conn = sqlite3.connect(db_path)
    for _ in range(2):
        conn.execute("INSERT INTO collection (printing_id, finish, status, acquired_at, source) "
                     "VALUES ('p1', 'nonfoil', 'owned', 'now', 'test')")
    conn.commit()
    ids = [r[0] for r in conn.execute("SELECT id FROM collection ORDER BY id")]
    conn.close()
    cid = call(db_path, "POST", "/api/cubes", {"name": "C"})[1]["id"]
    status, cube = call(db_path, "POST", f"/api/cubes/{cid}/hold", {"copy_ids": ids})
    assert (status, [c["copy_id"] for c in cube["copies"]]) == (200, ids)
    status, out = call(db_path, "POST", f"/api/cubes/{cid}/hold", {"copy_ids": [ids[0], 999]})
    assert status == 400 and "copy 999" in out["error"] and f"copy {ids[0]}" in out["error"]
    status, cube = call(db_path, "POST", f"/api/cubes/{cid}/release", {"copy_ids": [ids[0]]})
    assert (status, [c["copy_id"] for c in cube["copies"]]) == (200, [ids[1]])
    assert call(db_path, "POST", f"/api/cubes/{cid}/release", {"copy_ids": [ids[0]]})[0] == 400
    assert call(db_path, "POST", f"/api/cubes/{cid}/hold", {"copy_ids": "x"})[0] == 400
    assert call(db_path, "DELETE", f"/api/cubes/{cid}?packs=detach")[0] == 200
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM cube_copies").fetchone()[0] == 0


def test_the_v60_migration_adds_cube_copies_and_its_triggers_to_a_v59_database(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TABLE cube_copies")
    conn.execute("DELETE FROM schema_version")
    conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (59, 'x')")
    conn.commit()
    from mtg_collector.db.schema import SCHEMA_VERSION, get_current_version
    init_db(conn)
    assert get_current_version(conn) == SCHEMA_VERSION
    triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert {"cube_copies_not_in_deck", "deck_cards_not_in_cube_insert",
            "deck_cards_not_in_cube_update", "cube_copies_follow_collection_delete"} <= triggers
    conn.close()


def test_a_batch_with_a_copy_a_cube_holds_is_not_reversed(db_path):
    from mtg_collector.db.models import BatchRepository, CubeRepository
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO batches (batch_uuid, batch_type, created_at) "
                 "VALUES ('u', 'deck_acquire', 'now')")
    conn.execute("INSERT INTO collection (printing_id, finish, status, acquired_at, source, "
                 "batch_id) VALUES ('p1', 'nonfoil', 'owned', 'now', 'test', 1)")
    cubes = CubeRepository(conn)
    cube = cubes.add({"name": "C"})
    copy = conn.execute("SELECT id FROM collection").fetchone()[0]
    cubes.hold_copies(cube, [copy])
    with pytest.raises(ValueError):
        BatchRepository(conn).reverse_batch(1)
    assert conn.execute("SELECT COUNT(*) FROM collection").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM cube_copies").fetchone()[0] == 1


def test_cube_packs_over_the_api(db_path):
    conn = sqlite3.connect(db_path)
    ts = "2026-01-01T00:00:00Z"
    for name in ("P1", "P2"):
        conn.execute("INSERT INTO decks (name, state_id, created_at, updated_at) "
                     "VALUES (?, 1, ?, ?)", (name, ts, ts))
    conn.commit()
    ids = [r[0] for r in conn.execute("SELECT id FROM decks ORDER BY id")]
    _, cube = call(db_path, "POST", "/api/cubes", {"name": "PC"})
    cid = cube["id"]
    status, cube = call(db_path, "POST", f"/api/cubes/{cid}/add-packs", {"deck_ids": ids})
    assert (status, [p["id"] for p in cube["packs"]]) == (200, ids)
    assert call(db_path, "POST", f"/api/cubes/{cid}/add-packs", {"deck_ids": []})[0] == 400
    assert call(db_path, "POST", f"/api/cubes/{cid}/remove-packs", {"deck_ids": [999]})[0] == 400
    status, cube = call(db_path, "POST", f"/api/cubes/{cid}/remove-packs", {"deck_ids": ids[:1]})
    assert [p["id"] for p in cube["packs"]] == ids[1:]
    assert call(db_path, "DELETE", f"/api/cubes/{cid}")[0] == 400
    assert call(db_path, "DELETE", f"/api/cubes/{cid}?packs=delete")[0] == 200
    left = [r[0] for r in sqlite3.connect(db_path).execute("SELECT id FROM decks")]
    assert left == ids[:1]


def test_add_packs_over_the_api_refuses_another_cubes_deck_and_an_unknown_cube(db_path):
    conn = sqlite3.connect(db_path)
    ts = "2026-01-01T00:00:00Z"
    for name in ("P1", "P2"):
        conn.execute("INSERT INTO decks (name, state_id, created_at, updated_at) "
                     "VALUES (?, 1, ?, ?)", (name, ts, ts))
    conn.commit()
    ids = [r[0] for r in conn.execute("SELECT id FROM decks ORDER BY id")]
    theirs = call(db_path, "POST", "/api/cubes", {"name": "Theirs"})[1]["id"]
    mine = call(db_path, "POST", "/api/cubes", {"name": "Mine"})[1]["id"]
    assert call(db_path, "POST", f"/api/cubes/{theirs}/add-packs", {"deck_ids": ids[1:]})[0] == 200
    status, out = call(db_path, "POST", f"/api/cubes/{mine}/add-packs", {"deck_ids": ids})
    assert status == 400 and "Theirs" in out["error"]
    assert call(db_path, "GET", f"/api/cubes/{mine}")[1]["packs"] == []
    for action in ("add-packs", "remove-packs"):
        assert call(db_path, "POST", f"/api/cubes/999/{action}", {"deck_ids": ids})[0] == 404


def test_the_buy_list_names_the_preferred_printings_set(db_path):
    _, made = call(db_path, "POST", "/api/cubes", {"name": "C"})
    status, cube = call(db_path, "PUT", f"/api/cubes/{made['id']}/list",
                        {"lines": [{"oracle_id": "o1", "qty": 2, "printing_id": "p1"}]})
    assert [(b["qty"], b["printing_id"], b["set_code"]) for b in cube["buy_list"]] == [(2, "p1", "tst")]


def _seed_display(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO sets (set_code, set_name, released_at) VALUES ('old', 'Old', '2001-01-01')")
    conn.execute("INSERT INTO sets (set_code, set_name, released_at) VALUES ('new', 'New', '2020-01-01')")
    conn.execute("INSERT INTO sets (set_code, set_name, released_at, digital) "
                 "VALUES ('dig', 'Digital', '2024-01-01', 1)")
    conn.execute("UPDATE cards SET type_line='Creature — Elf', mana_cost='{1}{G}', cmc=2, "
                 "colors='[\"G\"]' WHERE oracle_id='o1'")
    conn.execute("INSERT INTO cards (oracle_id, name, type_line, mana_cost, cmc, colors) "
                 "VALUES ('o2', 'Card 2', 'Instant', '{R}', 1, '[\"R\"]')")
    conn.execute("UPDATE printings SET image_uri='img-p1' WHERE printing_id='p1'")
    for pid, oid, code, cn, uri in [("p2", "o1", "new", "9", "img-p2"),
                                    ("q1", "o2", "old", "5", "img-q-old"),
                                    ("q2", "o2", "new", "6", "img-q-new"),
                                    ("q3", "o2", "dig", "7", "img-q-dig")]:
        conn.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, "
                     "rarity, finishes, image_uri) VALUES (?, ?, ?, ?, 'common', '[\"nonfoil\"]', ?)",
                     (pid, oid, code, cn, uri))
    for code, cn, price in [("tst", "1", 1.5), ("new", "9", 9.0), ("new", "6", 0.25)]:
        conn.execute("INSERT INTO latest_prices (set_code, collector_number, source, price_type, "
                     "price, observed_at) VALUES (?, ?, 'tcgplayer', 'normal', ?, 'now')",
                     (code, cn, price))
    conn.execute("INSERT INTO collection (printing_id, finish, status, acquired_at, source) "
                 "VALUES ('p2', 'nonfoil', 'owned', 'now', 'test')")
    conn.commit()
    copy_id = conn.execute("SELECT id FROM collection").fetchone()[0]
    conn.close()
    return copy_id


def test_the_cube_document_carries_what_the_page_groups_sorts_and_pictures_by(db_path):
    copy_id = _seed_display(db_path)
    cid = call(db_path, "POST", "/api/cubes", {"name": "C"})[1]["id"]
    call(db_path, "PUT", f"/api/cubes/{cid}/list", {"lines": [
        {"oracle_id": "o1", "qty": 1, "printing_id": "p1"}, {"oracle_id": "o2", "qty": 1}]})
    call(db_path, "POST", f"/api/cubes/{cid}/hold", {"copy_ids": [copy_id]})
    # Take the held copy off the list so it shows as not on the list.
    call(db_path, "PUT", f"/api/cubes/{cid}/list", {"lines": [{"oracle_id": "o2", "qty": 1}]})
    _, cube = call(db_path, "GET", f"/api/cubes/{cid}")
    line = cube["lines"][0]
    assert (line["type_line"], line["mana_cost"], line["cmc"], line["colors"], line["rarity"],
            line["image_uri"], line["price"]) == (
        "Instant", "{R}", 1, ["R"], "common", "img-q-new", 0.25)
    extra = cube["not_on_list"][0]
    assert (extra["type_line"], extra["mana_cost"], extra["cmc"], extra["colors"], extra["rarity"],
            extra["image_uri"], extra["price"]) == (
        "Creature — Elf", "{1}{G}", 2, ["G"], "common", "img-p2", 9.0)


def test_the_cube_read_carries_rules_text_each_copys_set_and_number_and_the_rule_set_name(
        db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE cards SET oracle_text = 'Flying' WHERE oracle_id = 'o1'")
    conn.execute("INSERT INTO cards (oracle_id, name, type_line, oracle_text) "
                 "VALUES ('o2', 'Front // Back', 'Instant', 'Front text')")
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('oth', 'Other Set')")
    faces = json.dumps({"card_faces": [{"oracle_text": "Front text"},
                                       {"oracle_text": "Back text"}]})
    for pid, oid, code, cn, raw in [("p2", "o2", "tst", "2", faces),
                                    ("p1-oth", "o1", "oth", "41", None)]:
        conn.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, "
                     "rarity, finishes, raw_json) VALUES (?, ?, ?, ?, 'rare', '[\"nonfoil\"]', ?)",
                     (pid, oid, code, cn, raw))
    order = conn.execute("INSERT INTO orders (source, created_at) VALUES ('other', 'now')").lastrowid
    copies = []
    for status in ("owned", "ordered", "owned", "ordered", "owned"):
        copies.append(conn.execute(
            "INSERT INTO collection (printing_id, finish, status, acquired_at, source, order_id) "
            "VALUES ('p1-oth', 'nonfoil', ?, 'now', 'test', ?)",
            (status, order if status == "ordered" else None)).lastrowid)
    conn.commit()
    conn.close()
    held, ordered, extra, unheld, loose = copies
    cid = call(db_path, "POST", "/api/cubes", {"name": "C"})[1]["id"]
    call(db_path, "POST", f"/api/cubes/{cid}/build",
         {"set_code": "tst", "no_basics": True,
          "qty": {"common": 1, "uncommon": 1, "rare": 2, "mythic": 1}})
    call(db_path, "POST", f"/api/cubes/{cid}/hold", {"copy_ids": [held, ordered, extra]})
    _, cube = call(db_path, "GET", f"/api/cubes/{cid}")
    lines = {ln["oracle_id"]: ln for ln in cube["lines"]}
    # Each copy on order names its order; no other copy does.
    assert [(c["copy_id"], c["order_id"]) for c in lines["o1"]["held_on_order"]] == [(ordered, order)]
    assert [(c["copy_id"], c["order_id"]) for c in lines["o1"]["on_order"]] == [(unheld, order)]
    assert all("order_id" not in c for c in lines["o1"]["held"] + cube["not_on_list"])
    assert lines["o1"]["oracle_text"] == "Flying"
    assert lines["o2"]["oracle_text"] == "Front text\n//\nBack text"
    assert [(c["copy_id"], c["oracle_text"]) for c in cube["not_on_list"]] == [(extra, "Flying")]
    for bucket, copy_id in (("held", held), ("held_on_order", ordered), ("free", loose)):
        copy = lines["o1"][bucket][0]
        assert (copy["copy_id"], copy["set_code"], copy["collector_number"]) == (
            copy_id, "oth", "41")
    assert cube["source_rule"]["set_name"] == "Test Set"


def test_the_page_s_read_carries_every_printing_its_card_sheet_opens_on(db_path):
    """The printing each line shows and the one each copy is, as /api/card says it."""
    copy_id = _seed_display(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE printings SET power = '1', toughness = '1', artist = 'An Artist', "
                 "flavor_text = 'Said once.' WHERE printing_id = 'p2'")
    held = conn.execute("SELECT printing_id FROM collection WHERE id = ?", (copy_id,)).fetchone()[0]
    conn.commit()
    conn.close()
    cid = call(db_path, "POST", "/api/cubes", {"name": "C"})[1]["id"]
    call(db_path, "PUT", f"/api/cubes/{cid}/list", {"lines": [
        {"oracle_id": "o1", "qty": 1, "printing_id": "p1"}, {"oracle_id": "o2", "qty": 1}]})
    _, cube = call(db_path, "POST", f"/api/cubes/{cid}/hold", {"copy_ids": [copy_id]})
    printings = {(p["set_code"], p["collector_number"]): p for p in cube["printings"]}
    assert {(ln["set_code"], ln["collector_number"]) for ln in cube["lines"]} <= set(printings)
    whole = next(p for p in cube["printings"] if p["printing_id"] == held)
    assert (whole["power"], whole["artist"], whole["flavor_text"]) == ("1", "An Artist", "Said once.")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    copies = whole.pop("copies")
    assert whole == card_detail(conn, held)
    assert [(c["id"], c["cube_name"]) for c in copies] == [(copy_id, "C")]
    conn.close()


def test_a_line_names_its_preferred_printing_for_image_and_price(db_path):
    _seed_display(db_path)
    cid = call(db_path, "POST", "/api/cubes", {"name": "C"})[1]["id"]
    _, cube = call(db_path, "PUT", f"/api/cubes/{cid}/list",
                   {"lines": [{"oracle_id": "o1", "qty": 1, "printing_id": "p1"}]})
    line = call(db_path, "GET", f"/api/cubes/{cid}")[1]["lines"][0]
    assert (line["image_uri"], line["price"], line["rarity"]) == ("img-p1", 1.5, "rare")


def test_a_foil_only_printing_is_priced_in_foil_and_so_is_a_foil_copy(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, "
                 "finishes) VALUES ('pf', 'o1', 'tst', '2', 'rare', '[\"foil\"]')")
    for cn, kind, price in [("2", "foil", 7.0), ("2", "normal", 1.0), ("1", "foil", 3.0),
                            ("1", "normal", 1.5)]:
        conn.execute("INSERT INTO latest_prices (set_code, collector_number, source, price_type, "
                     "price, observed_at) VALUES ('tst', ?, 'tcgplayer', ?, ?, 'now')",
                     (cn, kind, price))
    conn.execute("INSERT INTO collection (printing_id, finish, status, acquired_at, source) "
                 "VALUES ('p1', 'foil', 'owned', 'now', 'test')")
    conn.commit()
    conn.close()
    cid = call(db_path, "POST", "/api/cubes", {"name": "C"})[1]["id"]
    call(db_path, "POST", f"/api/cubes/{cid}/hold", {"copy_ids": [1]})
    _, cube = call(db_path, "PUT", f"/api/cubes/{cid}/list",
                   {"lines": [{"oracle_id": "o1", "qty": 1, "printing_id": "pf"}]})
    cube = call(db_path, "GET", f"/api/cubes/{cid}")[1]
    assert cube["lines"][0]["price"] == 7.0
    call(db_path, "PUT", f"/api/cubes/{cid}/list", {"lines": []})
    assert call(db_path, "GET", f"/api/cubes/{cid}")[1]["not_on_list"][0]["price"] == 3.0


@pytest.fixture
def bolt_db(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('isd', 'Innistrad')")
    conn.execute("INSERT INTO cards (oracle_id, name, type_line) VALUES ('bolt', 'Lightning Bolt', 'Instant')")
    conn.execute("INSERT INTO cards (oracle_id, name, type_line) VALUES ('snap', 'Snapcaster Mage', 'Creature')")
    # The lower collector number has the later printing_id, so only the collector-number
    # order (not the id tiebreak) picks p-snap-z.
    for pid, oid, st, cn in (("p-bolt", "bolt", "tst", "2"), ("p-snap-a", "snap", "isd", "78"),
                             ("p-snap-z", "snap", "isd", "9")):
        conn.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, "
            "number_sortable, rarity, finishes) VALUES (?, ?, ?, ?, ?, 'rare', '[\"nonfoil\"]')",
            (pid, oid, st, cn, number_sortable(cn)))
    conn.commit()
    conn.close()
    return db_path


def test_a_pasted_list_replaces_the_list_with_the_printing_each_set_names(bolt_db):
    cid = call(bolt_db, "POST", "/api/cubes", {"name": "P"})[1]["id"]
    call(bolt_db, "PUT", f"/api/cubes/{cid}/lines/o1", {"qty": 1})

    status, cube = call(bolt_db, "POST", f"/api/cubes/{cid}/paste",
                        {"decklist": "2 Lightning Bolt\n\n1 Snapcaster Mage [ISD]"})

    assert status == 200
    assert {x["oracle_id"]: (x["qty"], x["printing_id"]) for x in cube["lines"]} == {
        "bolt": (2, None), "snap": (1, "p-snap-z")}


def test_a_paste_with_unknown_names_names_every_line_and_changes_nothing(bolt_db):
    cid = call(bolt_db, "POST", "/api/cubes", {"name": "P"})[1]["id"]
    call(bolt_db, "PUT", f"/api/cubes/{cid}/lines/o1", {"qty": 1})
    before = _snapshot(bolt_db)

    status, out = call(bolt_db, "POST", f"/api/cubes/{cid}/paste",
                       {"decklist": "1 Nope One\n2 Lightning Bolt\n1 Nope Two"})

    assert status == 400
    assert out["details"] == ["Line 1: card not found: Nope One", "Line 3: card not found: Nope Two"]
    assert _snapshot(bolt_db) == before


def test_a_paste_names_a_set_the_card_was_not_printed_in(bolt_db):
    cid = call(bolt_db, "POST", "/api/cubes", {"name": "P"})[1]["id"]
    status, out = call(bolt_db, "POST", f"/api/cubes/{cid}/paste",
                       {"decklist": "1 Lightning Bolt [ISD]\nbolt"})
    assert status == 400 and len(out["details"]) == 2


def test_the_card_search_finds_cards_by_name_owned_or_not(bolt_db):
    def get(url):
        handler = bare_handler()
        handler.db_path = bolt_db
        handler.path = url
        out = []
        handler._send_json = lambda obj, status=200: out.append((status, obj))
        handler.do_GET()
        return out[-1]

    status, found = get("/api/cards/search?q=light+bol")
    assert (status, [c["name"] for c in found]) == (200, ["Lightning Bolt"])
    assert get("/api/cards/search?q=+")[0] == 400


def test_a_pack_carries_the_colour_identity_of_its_cards_in_wubrg_order(db_path):
    conn = sqlite3.connect(db_path)
    ts = "2026-01-01T00:00:00Z"
    conn.execute("UPDATE cards SET color_identity='[\"G\"]' WHERE oracle_id='o1'")
    conn.execute("INSERT INTO cards (oracle_id, name, type_line, color_identity) "
                 "VALUES ('o2', 'Card 2', 'Instant', '[\"B\"]')")
    conn.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, "
                 "rarity, finishes) VALUES ('p2', 'o2', 'tst', '2', 'common', '[\"nonfoil\"]')")
    conn.execute("INSERT INTO decks (name, state_id, created_at, updated_at) "
                 "VALUES ('Pack', 1, ?, ?)", (ts, ts))
    conn.execute("INSERT INTO decks (name, state_id, created_at, updated_at) "
                 "VALUES ('Empty', 1, ?, ?)", (ts, ts))
    deck_id, empty_id = [r[0] for r in conn.execute("SELECT id FROM decks ORDER BY id")]
    for pid in ("p1", "p2", "p1"):
        conn.execute("INSERT INTO deck_cards (deck_id, printing_id) VALUES (?, ?)", (deck_id, pid))
    conn.commit()
    conn.close()
    cid = call(db_path, "POST", "/api/cubes", {"name": "C"})[1]["id"]
    call(db_path, "POST", f"/api/cubes/{cid}/add-packs", {"deck_ids": [deck_id, empty_id]})

    packs = call(db_path, "GET", f"/api/cubes/{cid}")[1]["packs"]

    assert [(p["id"], p["card_count"], p["color_identity"]) for p in packs] == [
        (deck_id, 3, ["B", "G"]), (empty_id, 0, [])]


def test_cube_metadata_is_stored_and_returned_over_the_api(db_path):
    status, made = call(db_path, "POST", "/api/cubes",
                        {"name": "C", "metadata": {"kind": "set", "n": 2}})
    assert (status, made["metadata"]) == (201, {"kind": "set", "n": 2})
    cid = made["id"]
    status, cube = call(db_path, "PUT", f"/api/cubes/{cid}", {"metadata": {"foil": False}})
    assert (status, cube["metadata"]) == (200, {"foil": False})
    assert call(db_path, "GET", f"/api/cubes/{cid}")[1]["metadata"] == {"foil": False}
    assert call(db_path, "GET", "/api/cubes")[1][0]["metadata"] == {"foil": False}


@pytest.mark.parametrize("metadata", [
    {"qty": {"common": 2}}, {"n": float("nan")}, {"": 1}, "", None,
])
def test_a_bad_metadata_value_over_the_api_is_a_400_that_changes_nothing(db_path, metadata):
    cid = call(db_path, "POST", "/api/cubes", {"name": "C", "metadata": {"a": 1}})[1]["id"]
    before = call(db_path, "GET", "/api/cubes")
    for method, path, body in (("POST", "/api/cubes", {"name": "New"}),
                               ("PUT", f"/api/cubes/{cid}", {"name": "Renamed"})):
        status, out = call(db_path, method, path, {**body, "metadata": metadata})
        assert status == 400 and "metadata" in out["error"]
    assert call(db_path, "GET", "/api/cubes") == before


def test_the_v65_migration_gives_a_v64_database_cubes_empty_metadata(db_path):
    cid = call(db_path, "POST", "/api/cubes",
               {"name": "C", "description": "d", "storage_location": "shelf"})[1]["id"]
    call(db_path, "POST", f"/api/cubes/{cid}/build",
         {"set_code": "tst", "no_basics": True,
          "qty": {"common": 1, "uncommon": 1, "rare": 3, "mythic": 1}})
    before = call(db_path, "GET", f"/api/cubes/{cid}")[1]
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TABLE IF EXISTS cube_metadata")
    conn.execute("DELETE FROM schema_version")
    conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (64, 'x')")
    conn.commit()
    from mtg_collector.db.schema import SCHEMA_VERSION, get_current_version
    init_db(conn)
    assert get_current_version(conn) == SCHEMA_VERSION
    conn.close()
    cube = call(db_path, "GET", f"/api/cubes/{cid}")[1]
    assert cube["metadata"] == {}
    assert cube == before
    assert (cube["name"], cube["description"], cube["storage_location"]) == ("C", "d", "shelf")
    assert cube["source_rule"]["set_code"] == "tst" and cube["lines"][0]["qty"] == 3


def test_the_cube_list_totals_each_cubes_lines_and_names_its_packs(db_path):
    conn = sqlite3.connect(db_path)
    ts = "2026-01-01T00:00:00Z"
    conn.execute("INSERT INTO decks (name, state_id, created_at, updated_at) "
                 "VALUES ('Pack', 1, ?, ?)", (ts, ts))
    for status in ("owned", "ordered", "ordered", "owned"):
        conn.execute("INSERT INTO collection (printing_id, finish, acquired_at, source, status) "
                     "VALUES ('p1', 'nonfoil', ?, 'test', ?)", (ts, status))
    ids = [r[0] for r in conn.execute("SELECT id FROM collection ORDER BY id")]
    deck_id = conn.execute("SELECT id FROM decks").fetchone()[0]
    conn.execute("INSERT INTO deck_cards (deck_id, collection_id, printing_id) VALUES (?, ?, 'p1')",
                 (deck_id, ids[3]))
    conn.commit()
    conn.close()
    full = call(db_path, "POST", "/api/cubes", {"name": "Full"})[1]["id"]
    empty = call(db_path, "POST", "/api/cubes", {"name": "Empty"})[1]["id"]
    call(db_path, "PUT", f"/api/cubes/{full}/lines/o1", {"qty": 9})
    call(db_path, "POST", f"/api/cubes/{full}/add-packs", {"deck_ids": [deck_id]})
    call(db_path, "POST", f"/api/cubes/{full}/hold", {"copy_ids": ids[:2]})

    listed = {c["id"]: c for c in call(db_path, "GET", "/api/cubes")[1]}

    for cube_id in (full, empty):
        cube = call(db_path, "GET", f"/api/cubes/{cube_id}")[1]
        for total, count in (("held", "held"), ("on_order", "held_on_order"), ("to_buy", "to_buy")):
            assert listed[cube_id][total] == sum(ln["counts"][count] for ln in cube["lines"]), total
        assert listed[cube_id]["packs"] == cube["packs"]
    assert (listed[full]["held"], listed[full]["on_order"], listed[full]["to_buy"]) == (2, 1, 5)
    assert [(p["id"], p["name"]) for p in listed[full]["packs"]] == [(deck_id, "Pack")]


def test_the_cubes_route_searches_as_list_cubes_does(world):  # noqa: F811
    _, bravo = [world.ok("create_cube", name=n)["cube"]["id"] for n in ("Alpha", "Bravo")]

    def ids(url):
        return [c["id"] for c in world.api("GET", url)]

    assert ids("/api/cubes?q=-alpha") == [bravo]
    assert [c["id"] for c in world.ok("list_cubes", q="-alpha")["cubes"]] == [bravo]
    assert len(ids("/api/cubes")) == 2
