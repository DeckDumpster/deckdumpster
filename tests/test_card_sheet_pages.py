"""Every page that opens the card modal opens it before its reads are in, then fills it.

Tier 1 -- the real handler over a copy of the fixture database, in a browser. Boosters,
which needs booster data, is walked by test_sheets_page_loads.py.

To run: uv run pytest tests/test_card_sheet_pages.py -v
"""

import re
import sqlite3
import threading
from functools import partial
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from tests.legacy_handler import BoundCrackPackHandler

STATIC = Path(cps.__file__).resolve().parent.parent / "static"

#: The reads the sheet fills from.
WAITING = ":is(.none, .sect, .pricebox)[role=status]"
READS = re.compile(r"/api/(card/|price-history/|collection/copies\?)")


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def site(fixture_copy, browser):
    """A page, and the address of each page that shows one owned copy of a legendary creature."""
    db = sqlite3.connect(fixture_copy)
    printing, oracle, name, set_code = db.execute(
        "SELECT p.printing_id, p.oracle_id, c.name, p.set_code FROM printings p"
        " JOIN cards c ON c.oracle_id = p.oracle_id"
        " JOIN prices pr ON pr.set_code = p.set_code AND pr.collector_number = p.collector_number"
        " WHERE c.type_line LIKE 'Legendary Creature%' AND p.finishes LIKE '%\"nonfoil\"%'"
        " AND p.layout = 'normal' ORDER BY p.set_code, p.number_sortable LIMIT 1").fetchone()
    order = db.execute("INSERT INTO orders (order_number, source, created_at)"
                       " VALUES ('1', 'other', '2026-01-01')").lastrowid
    batch = db.execute("INSERT INTO batches (batch_uuid, name, batch_type, created_at)"
                       " VALUES ('shop', 'Shop', 'manual_id', '2026-01-01')").lastrowid

    def copy():
        return db.execute(
            "INSERT INTO collection (printing_id, finish, condition, status, acquired_at, source, order_id, batch_id)"
            " VALUES (?, 'nonfoil', 'Near Mint', 'owned', '2026-01-01', 'test', ?, ?)",
            (printing, order, batch)).lastrowid

    copies = [copy() for _ in range(5)]
    db.commit()
    db.close()

    httpd = cps.ThreadingHTTPServer(("127.0.0.1", 0), partial(BoundCrackPackHandler, None, STATIC, str(fixture_copy)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(lambda url: not url.startswith(base), lambda route: route.abort())

    def post(path, data):
        answer = page.request.post(base + path, data=data)
        assert answer.ok, (path, answer.text())
        return answer.json()

    def holder(kind, copy_id, **more):
        made = post(f"/api/{kind}", {"name": "One", **more})
        zone = {"zone": "mainboard"} if kind == "decks" else {}
        post(f"/api/{kind}/{made['id']}/cards", {"collection_ids": [copy_id], **zone})
        return f"/{kind}/{made['id']}"

    cube = post("/api/cubes", {"name": "One"})["id"]
    assert page.request.put(f"{base}/api/cubes/{cube}/lines/{oracle}", data={"qty": 1}).ok
    paths = {
        "collection": "/collection", "set": f"/sets/{set_code}", "cube": f"/cubes/{cube}",
        "order": f"/orders/{order}", "batch": f"/batches/{batch}",
        "binder": holder("binders", copies[0]), "box": holder("boxes", copies[1]),
        "deck": holder("decks", copies[2], state="constructed"),
        "builder": f"/deck-builder/{post('/api/deck-builder', {'commander_oracle_id': oracle})['deck_id']}",
    }
    yield page, base, paths, name
    ctx.close()
    httpd.shutdown()
    httpd.server_close()
    assert errors == []


@pytest.mark.parametrize("which", ["collection", "set", "cube", "order", "batch", "binder", "box", "deck", "builder"])
def test_the_sheet_opens_at_once_and_fills_in(site, which):
    page, base, paths, name = site
    held = []
    page.goto(base + paths[which])
    entry = page.locator(".cmd[data-cmd]" if which == "builder" else
                         f'[data-i]:has-text("{name}"), [data-i][title^="{name}"], [data-i]:has([alt="{name}"])').first
    expect(entry).to_be_visible()
    page.route(READS, lambda route: held.append(route))

    named = entry.locator(".nm")   # a tile is its image; a row's other cells are searches
    (named.first if named.count() else entry).click()
    sheet = page.locator(".sheet")
    expect(sheet.locator(".ctitle h2")).to_have_text(name)
    # Every page's own read has brought the rules; only the copies and the prices are waited for,
    # and a cube's page has read the copies too.
    expect(sheet.locator(WAITING)).to_have_count(1 if which == "cube" else 2)
    rules = sheet.locator(".oracle").inner_text() if which not in ("collection", "set") else None
    assert rules is None or rules.strip()

    page.unroute(READS)
    for route in held:
        route.continue_()
    expect(sheet.locator(WAITING)).to_have_count(0)
    expect(sheet.locator("[role=alert]")).to_have_count(0)
    assert sheet.locator(".rules").inner_text().strip()
    assert rules in (None, sheet.locator(".oracle").inner_text())
    expect(sheet.locator(".copyline[data-c]")).to_have_count(5)
    expect(sheet.locator(".pricebox svg")).to_have_count(1)
    # No style of the page's own moves the modal's parts: the image starts where the modal does.
    top = sheet.locator(".cardsheet").bounding_box()["y"]
    assert abs(sheet.locator(".side .frame").bounding_box()["y"] - top) < 2
    expect(sheet.locator('[data-act="add-one"]')).to_be_visible()
