"""Every page that takes a card by name uses the one card-entry field (sp-0xolvf).

Tier 1 -- no container, no network, no browser. The pages are served through the real
handler on a bare socket and read as markup, as `test_page_header.py` does, and the card
searches behind their dropdowns are asked for what a row shows.

To run: uv run pytest tests/test_card_entry_pages.py -v
"""

import io
import json
import re
import sqlite3
from pathlib import Path

import pytest

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.models import CollectionEntry, CollectionRepository
from mtg_collector.db.schema import init_db
from tests.legacy_handler import bare_handler
from tests.test_page_header import _get, server  # noqa: F401 -- a fixture

STATIC = Path(cps.__file__).resolve().parent.parent / "static"

#: page URL -> the scripts of its own that build it.
PAGES = {
    "/collection": [],
    "/cubes/1": ["cube.js"],
    "/orders/1": [],
    "/binders/1": ["container-page.js", "binder.js"],
    "/boxes/1": ["container-page.js", "box.js"],
    "/deck-builder": ["deck-builder.js"],
}

#: What a page's own dropdown was made of before the field was shared.
OWN_DROPDOWN = ["autocomplete-list", "autocomplete-item", "acRender", "acAccept", "acHide",
                "acUpdate", 'class="ac-dropdown', 'class="ac-item', "ingest2/search-card",
                "search-candidate"]


@pytest.mark.parametrize("path", PAGES)
def test_the_page_uses_the_shared_field_and_no_dropdown_of_its_own(server, path):  # noqa: F811
    status, html = _get(server, path)
    assert status == 200
    assert re.search(r'<script src="/static/card-entry(\.[0-9a-f]+)?\.js">', html), path
    assert re.search(r'href="/static/card-entry(\.[0-9a-f]+)?\.css"', html), path
    source = html + "".join((STATIC / name).read_text() for name in PAGES[path])
    assert re.search(r"\bcardEntry\(", source), path
    assert [mark for mark in OWN_DROPDOWN if mark in source] == []


# -- what a card row shows: image, set and the caller's owned count ---------------------


def _card_json(printing_id, name, cn):
    return json.dumps({"id": printing_id, "name": name, "set": "isd", "collector_number": cn,
                       "finishes": ["nonfoil"], "image_uris": {"normal": f"/{printing_id}.jpg"}})


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "collection.sqlite")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name, released_at) VALUES ('isd', 'Innistrad', '2011-09-30')")
    conn.execute("INSERT INTO sets (set_code, set_name, released_at) VALUES ('m10', 'Magic 2010', '2009-07-17')")
    conn.execute("INSERT INTO cards (oracle_id, name, type_line) VALUES"
                 " ('bolt', 'Lightning Bolt', 'Instant'),"
                 " ('geist', 'Geist of Saint Traft', 'Legendary Creature')")
    for pid, oracle, name, set_code, cn in (
            ("bolt-isd", "bolt", "Lightning Bolt", "isd", "1"),
            ("bolt-m10", "bolt", "Lightning Bolt", "m10", "2"),
            ("geist-isd", "geist", "Geist of Saint Traft", "isd", "3")):
        conn.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, finishes,"
            " image_uri, raw_json, card_name) VALUES (?, ?, ?, ?, '[\"nonfoil\"]', ?, ?, ?)",
            (pid, oracle, set_code, cn, f"/{pid}.jpg", _card_json(pid, name, cn), name))
    copies = CollectionRepository(conn)
    for pid, status in (("bolt-m10", "owned"), ("bolt-m10", "owned"), ("bolt-m10", "sold"),
                        ("geist-isd", "owned"), ("bolt-isd", "ordered")):
        copies.add(CollectionEntry(id=None, printing_id=pid, finish="nonfoil", status=status))
    conn.commit()
    conn.close()
    return path


def _ask(db, method, path, body=None):
    handler = bare_handler()
    handler.db_path = db
    handler.path = path
    raw = json.dumps(body).encode() if body is not None else b""
    handler.headers = {"Content-Length": str(len(raw))}
    handler.rfile = io.BytesIO(raw)
    out = []
    handler._send_json = lambda obj, status=200: out.append((status, obj))
    getattr(handler, f"do_{method}")()
    status, answer = out[-1]
    assert status == 200, answer
    return answer


def test_the_catalogue_search_row_shows_an_owned_printing_and_the_cards_owned_count(db):
    (bolt,) = _ask(db, "GET", "/api/cards/search?q=bolt")
    assert (bolt["set_code"], bolt["collector_number"], bolt["image_uri"], bolt["owned"]) == (
        "m10", "2", "/bolt-m10.jpg", 2)


def test_the_printing_search_counts_the_owned_copies_of_each_printing(db):
    found = _ask(db, "POST", "/api/ingest2/search-card", {"query": "Lightning Bolt"})
    assert {c["printing_id"]: c["owned"] for c in found["candidates"]} == {
        "bolt-isd": 0, "bolt-m10": 2}


@pytest.mark.parametrize("query,found", [
    ("M10 2", ["bolt-m10"]), ("isd 3", ["geist-isd"]), ("isd 999", []),
    ("m10 #2", ["bolt-m10"]), ("M10 002", ["bolt-m10"]), ("M10 0002", ["bolt-m10"]), ("M10 0002 U", ["bolt-m10"])])
def test_the_printing_search_takes_a_set_and_number(db, query, found):
    answer = _ask(db, "POST", "/api/ingest2/search-card", {"query": query})
    assert [c["printing_id"] for c in answer["candidates"]] == found


def test_the_commander_search_row_carries_the_cards_owned_count(db):
    (geist,) = _ask(db, "GET", "/api/deck-builder/commanders?q=geist")
    assert (geist["set_code"], geist["image_uri"], geist["owned"]) == ("isd", "/geist-isd.jpg", 1)


# -- a picked printing is one of the image's candidates ---------------------------------


@pytest.mark.parametrize("matches", [[[{"printing_id": "bolt-isd"}]], []])
@pytest.mark.parametrize("endpoint", ["confirm", "correct"])
def test_a_printing_picked_in_the_field_is_saved_among_the_images_candidates(db, endpoint, matches):
    """The field's search saves nothing on a keystroke, and Recent resolves a confirmed
    card out of the image's candidates, so the pick itself has to put it there."""
    conn = sqlite3.connect(db)
    image_id = conn.execute(
        "INSERT INTO ingest_images (filename, stored_name, md5, status, disambiguated,"
        " scryfall_matches, created_at, updated_at)"
        " VALUES ('x.jpg', 'x.jpg', 'abc', 'DONE', ?, ?, 'then', 'then')",
        (json.dumps([None]), json.dumps(matches))).lastrowid
    conn.commit()
    conn.close()

    _ask(db, "POST", f"/api/ingest2/{endpoint}",
         {"image_id": image_id, "card_idx": 0, "printing_id": "bolt-m10", "finish": "nonfoil"})

    conn = sqlite3.connect(db)
    (saved,) = conn.execute(
        "SELECT scryfall_matches FROM ingest_images WHERE id = ?", (image_id,)).fetchone()
    conn.close()
    listed = [c["printing_id"] for c in (matches[0] if matches else [])]
    assert [c["printing_id"] for c in json.loads(saved)[0]] == ["bolt-m10", *listed]
