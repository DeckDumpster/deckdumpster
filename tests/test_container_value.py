"""One value for a set of copies: the price Collection's Price column shows.

A deck, a cube, a binder, a deck group and the whole collection each report
`total_value` as the sum, over their owned and ordered copies, of the displayed
price in the copy's own finish -- never what was paid. Every copy here has a
purchase price of 999 so a paid total cannot pass.

To run: uv run pytest tests/test_container_value.py -v
"""

import sqlite3
from urllib.parse import parse_qs

import pytest

from mtg_collector.db.models import CollectionRepository, CubeRepository
from tests.legacy_handler import bare_handler

NOW = "2025-01-01T00:00:00.000Z"

#: (finish, status) of the six copies; the finish picks the price column.
COPIES = [("nonfoil", "owned"), ("foil", "owned"), ("nonfoil", "ordered"),
          ("etched", "owned"), ("nonfoil", "owned"), ("nonfoil", "owned")]


def _priced_printings(conn, n):
    """n printings whose four prices (TCG and CK, nonfoil and foil) all differ."""
    rows = conn.execute(
        """SELECT p.printing_id, t.price, tf.price, c.price, cf.price
             FROM printings p
             JOIN latest_prices t ON t.set_code = p.set_code AND t.collector_number = p.collector_number
                  AND t.source = 'tcgplayer' AND t.price_type = 'normal'
             JOIN latest_prices tf ON tf.set_code = p.set_code AND tf.collector_number = p.collector_number
                  AND tf.source = 'tcgplayer' AND tf.price_type = 'foil'
             JOIN latest_prices c ON c.set_code = p.set_code AND c.collector_number = p.collector_number
                  AND c.source = 'cardkingdom' AND c.price_type = 'buylist_normal'
             JOIN latest_prices cf ON cf.set_code = p.set_code AND cf.collector_number = p.collector_number
                  AND cf.source = 'cardkingdom' AND cf.price_type = 'buylist_foil'
            WHERE t.price != tf.price AND t.price != c.price AND tf.price != cf.price
            ORDER BY p.printing_id LIMIT ?""", (n,)).fetchall()
    assert len(rows) == n, "the fixture lost its priced printings"
    return rows


def seed_containers(db_path):
    """Six copies split across a deck, a binder and a cube (directly and by a pack).

    Returns ({name: id}, {source: [price of each copy]}).
    """
    conn = sqlite3.connect(db_path)
    printings = _priced_printings(conn, len(COPIES))
    ids = []
    prices = {"tcg": [], "ck": []}
    for (pid, tcg, tcg_foil, ck, ck_foil), (finish, status) in zip(printings, COPIES):
        foil = finish != "nonfoil"
        prices["tcg"].append(tcg_foil if foil else tcg)
        prices["ck"].append(ck_foil if foil else ck)
        ids.append(conn.execute(
            "INSERT INTO collection (printing_id, finish, acquired_at, source, status, purchase_price)"
            " VALUES (?, ?, ?, 'manual', ?, 999)", (pid, finish, NOW, status)).lastrowid)

    def insert(sql, *args):
        return conn.execute(sql, args).lastrowid

    group = insert("INSERT INTO deck_groups (name, created_at, updated_at) VALUES ('G', ?, ?)", NOW, NOW)
    deck = insert("INSERT INTO decks (name, state_id, deck_group, created_at, updated_at)"
                  " VALUES ('D', 3, 'G', ?, ?)", NOW, NOW)
    pack = insert("INSERT INTO decks (name, state_id, created_at, updated_at)"
                  " VALUES ('Pack', 3, ?, ?)", NOW, NOW)
    empty = insert("INSERT INTO decks (name, state_id, created_at, updated_at)"
                   " VALUES ('Idea', 1, ?, ?)", NOW, NOW)
    cube = insert("INSERT INTO cubes (name, created_at, updated_at) VALUES ('C', ?, ?)", NOW, NOW)
    binder = insert("INSERT INTO binders (name, created_at, updated_at) VALUES ('B', ?, ?)", NOW, NOW)
    # Copies 0 and 1 are in the deck, 2 in the cube directly, 3 in the cube's pack.
    # Copies 4 and 5 are in the binder; 5 has been sold, so no total counts it.
    for d, i in ((deck, 0), (deck, 1), (pack, 3)):
        conn.execute("INSERT INTO deck_cards (deck_id, printing_id, collection_id, zone)"
                     " VALUES (?, ?, ?, 'mainboard')", (d, printings[i][0], ids[i]))
    conn.execute("INSERT INTO cube_copies (cube_id, collection_id) VALUES (?, ?)", (cube, ids[2]))
    conn.execute("INSERT INTO cube_packs (cube_id, deck_id) VALUES (?, ?)", (cube, pack))
    conn.execute("UPDATE collection SET binder_id = ? WHERE id IN (?, ?)", (binder, ids[4], ids[5]))
    conn.execute("UPDATE collection SET status = 'sold' WHERE id = ?", (ids[5],))
    conn.commit()
    conn.close()
    names = {"deck": deck, "pack": pack, "empty": empty, "cube": cube,
             "binder": binder, "group": group}
    return names, prices


@pytest.fixture
def world(fixture_copy):
    """(db path, {name: id}, {source: [price of each copy]})."""
    names, prices = seed_containers(fixture_copy)
    return str(fixture_copy), names, prices


def _call(db_path, method_name, *args):
    handler = bare_handler()
    handler.db_path = db_path
    out = []
    handler._send_json = lambda obj, status=200: out.append((status, obj))
    getattr(handler, method_name)(*args)
    status, body = out[-1]
    assert status == 200, body
    return body


def _total(prices, *copies):
    return round(sum(prices[i] for i in copies), 2)


def _set_price_source(db_path, value):
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE settings SET value = ? WHERE key = 'price_sources'", (value,))
    conn.commit()
    conn.close()


@pytest.mark.parametrize("sources", ["tcg,ck", "ck,tcg"])
def test_a_deck_totals_the_displayed_price_of_its_copies_in_the_list_and_on_its_own(world, sources):
    db, ids, prices = world
    _set_price_source(db, sources)
    price = prices[sources.split(",")[0]]
    want = {ids["deck"]: _total(price, 0, 1), ids["pack"]: _total(price, 3), ids["empty"]: 0}

    listed = {d["id"]: d["total_value"] for d in _call(db, "_api_decks_list")}

    assert {i: listed[i] for i in want} == want
    assert {i: _call(db, "_api_deck_get", i)["total_value"] for i in want} == want
    assert _call(db, "_api_builder_get", ids["deck"])["deck"]["total_value"] == want[ids["deck"]]


def test_a_cube_totals_the_copies_it_and_its_packs_hold(world):
    db, ids, prices = world
    want = _total(prices["tcg"], 2, 3)

    listed = _call(db, "_cubes_route", "GET", "/api/cubes", parse_qs(""))
    one = _call(db, "_cubes_route", "GET", f"/api/cubes/{ids['cube']}", parse_qs(""))

    assert [c["total_value"] for c in listed if c["id"] == ids["cube"]] == [want]
    assert one["total_value"] == want


def test_a_binder_and_a_deck_group_total_by_the_same_rule(world):
    db, ids, prices = world

    binder = _call(db, "_api_binder_get", ids["binder"])
    binders = _call(db, "_api_binders_list")
    group = _call(db, "_deck_groups_route", "GET", f"/api/deck-groups/{ids['group']}", {})
    groups = _call(db, "_deck_groups_route", "GET", "/api/deck-groups", {})

    assert binder["total_value"] == _total(prices["tcg"], 4)
    assert [b["total_value"] for b in binders if b["id"] == ids["binder"]] == [binder["total_value"]]
    assert group["total_value"] == _total(prices["tcg"], 0, 1)
    assert [g["total_value"] for g in groups if g["id"] == ids["group"]] == [group["total_value"]]


def test_the_whole_collection_total_matches_the_collection_page(world):
    db, _, prices = world
    want = _total(prices["tcg"], 0, 1, 2, 3, 4)

    from mtg_collector.routes.collection import collection_list

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    assert CollectionRepository(conn).stats()["total_value"] == want
    assert collection_list(lambda: conn, {}).obj["total_value"] == want
    conn.close()


def test_the_cube_list_seeks_each_cubes_own_copies(world):
    """Without ANALYZE, a bare `status IN` term makes SQLite walk every owned
    copy once per cube, which the values above cannot tell apart."""
    db, _, _ = world
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    statements = []
    conn.set_trace_callback(statements.append)
    CubeRepository(conn).list_all()
    conn.set_trace_callback(None)
    [query] = [s for s in statements if "FROM cubes cu" in s]

    plan = [r["detail"] for r in conn.execute("EXPLAIN QUERY PLAN " + query)]

    assert [step for step in plan if step.split()[1:2] == ["c"]] == [
        "SEARCH c USING INTEGER PRIMARY KEY (rowid=?)"]
    conn.close()
