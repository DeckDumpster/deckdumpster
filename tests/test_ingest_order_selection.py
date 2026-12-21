"""The one import page: orders, card lists and numbers at `/import` (sp-vk0isw, sp-189za2).

Tier 1 -- no container, no network. The real `static/import.html` runs in Chromium with
the parse/resolve/commit endpoints and the deck/binder/box lists answered by `page.route`,
as `test_tcg_batched_entry.py` drives its page. The last cases ask the real handler on a
bare socket or a bare method, for what a fake server cannot show.

To run: uv run pytest tests/test_ingest_order_selection.py -v
"""

import copy
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector import mcp_imports
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.schema import init_db
from tests.design_lint import lint
from tests.legacy_handler import bare_handler
from tests.test_page_header import _get, server  # noqa: F401 -- a fixture

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
BASE = "http://mtgc.test"


def _item(name="Lightning Bolt", cn="161", **kw):
    return {
        "card_name": name, "parsed_name": name, "set_hint": "", "set_code": "lea",
        "collector_number": cn, "printing_id": f"p{cn}", "image_uri": None,
        "condition": "Near Mint", "foil": False, "quantity": 1, "price": 3.5,
        "treatment": None, "rarity_hint": None, "error": None, "resolved": True, **kw,
    }


def _order(number, state, differences=(), items=None, seller="Seller"):
    return {
        "order_number": number, "seller_name": seller, "order_date": "2026-12-04",
        "total": 3.5, "import_state": state, "differences": list(differences),
        "items": items if items is not None else [_item()],
    }


QTY_DIFF = {"kind": "quantity", "printing_id": "p1", "finish": "nonfoil", "condition": "NM",
            "card_name": "Lightning Bolt", "set_code": "lea", "collector_number": "161",
            "stored": 1, "pasted": 2}

SUMMARY = {"cards_added": 1, "orders_created": 1, "orders_updated": 0,
           "orders_skipped": 0, "errors": [], "order_ids": [7]}

FOUND = {"printing_id": "p-found", "name": "Chosen Card", "set_code": "isd",
         "collector_number": "61", "image_uri": "", "finishes": ["nonfoil"], "owned": 0}

NOT_FOUND = _item("Missing Card", "9", printing_id=None, set_code=None, collector_number=None,
                  resolved=False, set_hint="Innistrad",
                  error="Card not found: Missing Card (run `mtg cache all` to populate)")


def _line(name, resolved=True, **kw):
    return {
        "index": 0, "name": name, "set_code": "isd", "collector_number": "141",
        "quantity": 1, "printing_id": "p141" if resolved else None, "image_uri": "",
        "resolved": resolved, "error": None if resolved else f"Could not find: {name} (XYZ)",
        "raw": {}, **kw,
    }


LINES = [_line("Falkenrath Marauders", quantity=2, raw={"Foil": "foil"}),
         _line("Lost Card", resolved=False, set_code="xyz", collector_number=None)]

IDS_NAMES = {"141": ("Falkenrath Marauders", "rare"), "61": ("Laboratory Maniac", "rare")}
RARITY = {"C": "common", "U": "uncommon", "R": "rare", "M": "mythic"}

TARGETS = {
    "/api/decks": [{"id": 3, "name": "Burn", "cube_id": None},
                   {"id": 4, "name": "Cube pack 1", "cube_id": 1}],
    "/api/binders": [{"id": 5, "name": "Trades"}],
    "/api/boxes": [{"id": 6, "name": "Bulk"}],
}


class Server:
    """What the page asks, answered; `posts[path]` holds each request body."""

    def __init__(self, orders=(), commit=None, lines=None, refuse=None):
        self.orders = list(orders)
        self.commit = commit or SUMMARY
        self.lines = lines if lines is not None else LINES
        self.refuse = refuse or {}
        self.posts = {}
        self.gets = []
        self.hold, self.held = set(), []

    def posted(self, path):
        return self.posts[path][-1]

    def _resolve(self, body):
        orders = copy.deepcopy(self.orders)
        for c in body.get("corrections", []):
            item = orders[c["order"]]["items"][c["index"]]
            if c["printing_id"] is None:
                item.update(printing_id=None, resolved=False, error="left out by a correction")
            else:
                item.update(printing_id=c["printing_id"], card_name=FOUND["name"],
                            set_code=FOUND["set_code"],
                            collector_number=FOUND["collector_number"],
                            resolved=True, error=None)
                orders[c["order"]]["differences"] = [
                    {**QTY_DIFF, "kind": "missing_in_stored", "card_name": FOUND["name"]}]
        return orders

    def _ids(self, body):
        resolved, failed = [], []
        for i, e in enumerate(body["entries"]):
            known = IDS_NAMES.get(e["collector_number"])
            if not known or e["set_code"] != "isd":
                error = ("Card not found (run `mtg cache all` to populate)"
                         if e["set_code"] == "isd" else f"Unknown set code '{e['set_code']}'")
                failed.append({"index": i, "rarity_code": e["rarity"], **e, "error": error})
                continue
            rarity = RARITY[e["rarity"]]
            resolved.append({
                "index": i, "rarity": rarity, "collector_number": e["collector_number"],
                "set_code": "isd", "set_name": "Innistrad", "foil": e["foil"],
                "printing_id": f"p{e['collector_number']}", "card_name": known[0],
                "image_uri": "", "actual_rarity": known[1],
                "rarity_mismatch": known[1] != rarity,
            })
        return {"resolved": resolved, "failed": failed, "set_errors": []}

    def answer(self, route):
        url = urlparse(route.request.url)
        path = url.path
        method = route.request.method
        body = json.loads(route.request.post_data) if method == "POST" else None
        if method == "POST":
            self.posts.setdefault(path, []).append(body)
        else:
            self.gets.append(path)
        if path in self.hold:
            self.held.append(route)
            return
        if path in ("/import", "/ingestor-order", "/ingestor-ids", "/import-csv"):
            route.fulfill(status=200, content_type="text/html",
                          body=(STATIC / "import.html").read_bytes())
            return
        if path.startswith("/static/"):
            asset = STATIC / path[len("/static/"):]
            kind = "text/css" if asset.suffix == ".css" else "application/javascript"
            route.fulfill(status=200, content_type=kind, body=asset.read_bytes())
            return
        if path in self.refuse:
            status, answer = self.refuse[path]
            route.fulfill(status=status, content_type="application/json", body=json.dumps(answer))
            return
        if path == "/api/order/parse":
            answer = [{"order_number": o["order_number"], "items": o["items"]} for o in self.orders]
        elif path == "/api/order/resolve":
            answer = self._resolve(body)
        elif path == "/api/order/commit":
            answer = self.commit
        elif path == "/api/import/parse":
            answer = {"format": "decklist", "rows": self.lines, "total_rows": len(self.lines)}
        elif path == "/api/import/resolve":
            answer = {"resolved": self.lines, "summary": {}}
        elif path == "/api/import/commit":
            answer = self.commit
        elif path == "/api/ingest-ids/resolve":
            answer = self._ids(body)
        elif path == "/api/ingest-ids/commit":
            answer = self.commit
        elif path == "/api/ingest2/search-card":
            answer = {"candidates": [FOUND]}
        elif path.startswith("/api/orders/"):
            oid = int(path.rsplit("/", 1)[1])
            answer = {"id": oid, "seller_name": {7: "Alpha", 8: "Beta"}[oid]}
        elif path in TARGETS:
            answer = TARGETS[path]
        else:
            route.fulfill(status=404, body="")
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answer))


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def opened(browser):
    """A page at `url` against a `Server`; any script error fails the test."""
    contexts, errors = [], []

    def go(server=None, url="/import", theme=None, **context):
        server = server or Server()
        ctx = browser.new_context(**context)
        contexts.append(ctx)
        if theme:
            ctx.add_init_script(f"localStorage.setItem('dd-theme', '{theme}')")
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", server.answer)
        page.goto(BASE + url)
        page.wait_for_selector("#input h2")
        return page, server

    yield go
    for ctx in contexts:
        ctx.close()
    assert not errors, errors


def _read_order(page):
    page.fill("#text", "pasted")
    page.click("[data-act=read]")
    page.wait_for_selector("[data-act=commit]")


def _read_list(page):
    page.fill("#text", "1 Falkenrath Marauders (ISD) 141")
    page.click("[data-act=read]")
    page.wait_for_selector("[data-act=commit]")


def _add_id(page, cn, set_code="isd", rarity=None, foil=None):
    if rarity:
        page.select_option("#qr", rarity)
    if foil is not None:
        page.set_checked("#qfoil", foil)
    page.fill("#qcn", cn)
    page.fill("#qset", set_code)
    page.press("#qset", "Enter")


def _read_ids(page, *numbers):
    for cn in numbers or ("141",):
        _add_id(page, cn, rarity="R")
    page.click("[data-act=read]")
    page.wait_for_selector("[data-act=commit]")


@pytest.fixture
def parsed(opened):
    def go(orders, commit=None):
        page, server = opened(Server(orders, commit))
        _read_order(page)
        return page, server

    return go


def _commit(page):
    page.click("[data-act=commit]")
    page.wait_for_selector(".done")


def _rows(page):
    return page.locator("#preview .trow")


def _row(page, text):
    return _rows(page).filter(has_text=text)


def _mixed():
    return [_order(f"OLD-{i}", "unchanged") for i in range(25)] + [_order("NEW-1", "new")]


# -- the order tab ----------------------------------------------------------------------


def test_new_order_is_checked_and_unchanged_ones_sit_collapsed_unchecked(parsed):
    page, _ = parsed(_mixed())

    assert page.locator(".ord input[data-pick]").count() == 26
    assert page.locator(".ord input[data-pick]:checked").count() == 1
    assert page.locator(".ord:has-text('NEW-1') input[data-pick]").is_checked()
    section = page.locator("details.unchanged")
    assert section.locator("summary").inner_text() == "25 orders already imported, unchanged"
    assert section.get_attribute("open") is None
    assert section.locator("input[data-pick]").count() == 25
    assert section.locator("input[data-pick]:checked").count() == 0
    assert page.inner_text("[data-act=commit]") == "Add 1 order, 1 card"


def test_commit_posts_only_the_checked_orders_and_says_what_was_left_out(parsed):
    page, server = parsed(_mixed(), {**SUMMARY, "cards_added": 2})
    _commit(page)

    assert [o["order_number"] for o in server.posted("/api/order/commit")["orders"]] == ["NEW-1"]
    assert page.locator(".done b").inner_text() == "Added 2 cards across 1 order, as ordered."
    assert "25 orders left out: already imported, or not ticked." in page.inner_text(".done")


def test_changed_order_lists_its_difference_and_can_be_checked_in(parsed):
    page, server = parsed(
        [_order("NEW-1", "new"), _order("CHG-1", "changed", [QTY_DIFF])],
        {**SUMMARY, "cards_added": 3, "orders_updated": 1})
    group = page.locator(".ord:has-text('CHG-1')")

    assert not group.locator("input[data-pick]").is_checked()
    assert "1 → 2" in group.locator(".diffs").inner_text()
    assert "Lightning Bolt" in group.locator(".diffs").inner_text()
    group.locator("input[data-pick]").check()
    assert page.inner_text("[data-act=commit]") == "Add 2 orders, 2 cards"
    _commit(page)
    assert [o["order_number"] for o in server.posted("/api/order/commit")["orders"]] == [
        "NEW-1", "CHG-1"]


def test_unchecking_the_only_checked_order_disables_the_button(parsed):
    page, _ = parsed(_mixed())
    page.locator(".ord:has-text('NEW-1') input[data-pick]").uncheck()

    assert page.locator("[data-act=commit]").is_disabled()
    assert page.inner_text("[data-act=commit]") == "Add 0 orders"


def _diff(kind, **kw):
    return {**QTY_DIFF, "kind": kind, **kw}


def test_every_kind_of_difference_has_its_line_and_names_are_not_markup(parsed):
    diffs = [
        _diff("missing_in_stored", card_name="Fire & <b>Ice</b>", stored=0, pasted=1),
        _diff("missing_in_paste", stored=1, pasted=0),
        _diff("price", stored=[1.0], pasted=[2.5]),
        {"kind": "total", "field": "shipping", "stored": 0.0, "pasted": 1.5},
    ]
    page, _ = parsed([_order("CHG-1", "changed", diffs, seller="<b>Evil</b>",
                             items=[_item("<b>Bold</b>")])])
    lines = page.locator(".diffs li").all_inner_texts()

    assert "Fire & <b>Ice</b> (LEA #161): added" in lines
    assert "Lightning Bolt (LEA #161): removed" in lines
    assert "Lightning Bolt (LEA #161): price $1.00 → $2.50" in lines
    assert "Shipping: $0.00 → $1.50" in lines
    assert "<b>Evil</b>" in page.inner_text(".ord")
    assert "<b>Bold</b>" in page.inner_text("#preview .trow")
    assert page.locator(".diffs b, .trow b b, .trow .nm b").count() == 0


def test_leaving_out_one_order_of_each_kind_is_said_in_the_singular(parsed):
    page, _ = parsed(
        [_order("NEW-1", "new"), _order("NEW-2", "new"), _order("OLD-1", "unchanged")])
    page.locator(".ord:has-text('NEW-2') input[data-pick]").uncheck()
    assert page.inner_text("[data-act=commit]") == "Add 1 order, 1 card"
    _commit(page)

    assert page.locator(".done b").inner_text() == "Added 1 card across 1 order, as ordered."
    assert "2 orders left out: already imported, or not ticked." in page.inner_text(".done")


@pytest.mark.parametrize("status", ["ordered", "owned"])
def test_the_chosen_status_reaches_the_commit(opened, status):
    page, server = opened(Server([_order("NEW-1", "new")]))
    page.click(f"[data-status={status}]")
    _read_order(page)
    _commit(page)

    assert server.posted("/api/order/commit")["status"] == status
    assert server.posted("/api/order/commit")["source"] == "order_import"


def test_the_text_and_format_of_an_order_are_sent(opened):
    page, server = opened(Server([_order("NEW-1", "new")]))
    page.select_option("#fmt", "ck_text")
    _read_order(page)

    assert server.posted("/api/order/parse") == {"text": "pasted", "format": "ck_text"}


def test_several_order_files_are_read_as_one_text(opened):
    page, server = opened(Server([_order("NEW-1", "new")]))
    page.set_input_files("#file", [
        {"name": "a.html", "mimeType": "text/html", "buffer": b"first"},
        {"name": "b.txt", "mimeType": "text/plain", "buffer": b"second"}])
    page.wait_for_function("document.querySelector('#text').value !== ''")

    assert page.input_value("#text") == "first\nsecond"
    assert "a.html, b.txt" in page.inner_text(".drop")


def test_an_order_line_not_in_the_set_named_is_not_found_and_its_substitute_is_not_added(opened):
    substituted = _item("Bloodline Keeper", "99", set_hint="Innistrad", treatment="Extended Art",
                        error="No printing of Bloodline Keeper in set Innistrad; used tmp 57")
    page, server = opened(Server([_order("NEW-1", "new", items=[_item(), substituted])]))
    _read_order(page)

    row = _row(page, "Bloodline Keeper")
    assert "bad" in row.get_attribute("class")
    assert "No printing matches this name and set · read as Innistrad (Extended Art)" in \
        row.inner_text()
    assert "tmp" not in page.inner_text("#preview")
    assert "1 not found" in page.inner_text(".counts")
    _commit(page)
    items = server.posted("/api/order/commit")["orders"][0]["items"]
    assert [i["printing_id"] for i in items] == ["p161", None]


@pytest.mark.parametrize("error,reason", [
    ("Card not found: Missing Card (run `mtg cache all` to populate)",
     "No printing matches this name and set · read as Innistrad"),
    ("Non-MTG product: Pikachu", "Non-MTG product: Pikachu"),
])
def test_an_order_line_says_why_it_was_not_found_without_naming_a_command(parsed, error, reason):
    page, _ = parsed([_order("NEW-1", "new", items=[{**NOT_FOUND, "error": error}])])

    assert reason in _row(page, "Missing Card").inner_text()
    assert "mtg cache" not in page.inner_text("#preview")


# -- the card list tab -------------------------------------------------------------------


def test_the_card_list_sends_text_and_format_and_counts_found_and_not_found(opened):
    page, server = opened(url="/import?k=list")
    page.select_option("#fmt", "moxfield")
    _read_list(page)

    assert server.posted("/api/import/parse") == {
        "text": "1 Falkenrath Marauders (ISD) 141", "format": "moxfield"}
    assert server.posted("/api/import/resolve")["format"] == "decklist"
    assert page.locator(".counts").inner_text().split("\n") == [
        "2 found", "1 not found", "Read as a deck list"]
    found = _row(page, "Falkenrath Marauders").inner_text()
    assert "ISD #141" in found and "foil" in found
    assert "Could not find: Lost Card (XYZ)" in _row(page, "Lost Card").inner_text()


def test_one_card_list_file_is_read(opened):
    page, _ = opened(url="/import?k=list")
    assert page.get_attribute("#file", "multiple") is None
    assert page.get_attribute("#file", "accept") == ".csv,.txt"
    page.set_input_files("#file", {"name": "l.txt", "mimeType": "text/plain", "buffer": b"1 Bolt"})
    page.wait_for_function("document.querySelector('#text').value !== ''")

    assert page.input_value("#text") == "1 Bolt"


def _fill_batch(page, name="", product="bundle", set_code="fdn"):
    page.click("details.batch summary")
    if name:
        page.fill("[data-b=name]", name)
    page.select_option("[data-b=product]", product)
    page.fill("[data-b=set]", set_code)


def test_the_batch_name_product_and_set_reach_the_card_list_commit(opened):
    page, server = opened(Server(commit={"cards_added": 2, "cards_skipped": 0, "errors": [],
                                         "batch_id": 12}), url="/import?k=list")
    _fill_batch(page, "Starter")
    _read_list(page)
    _commit(page)

    sent = server.posted("/api/import/commit")
    assert (sent["batch_name"], sent["product_type"], sent["batch_set_code"]) == (
        "Starter", "bundle", "fdn")
    assert sent["format"] == "decklist"
    assert [c["printing_id"] for c in sent["cards"]] == ["p141"]


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def test_an_unnamed_card_list_still_makes_a_dated_batch_with_its_product_and_set(opened):
    page, server = opened(url="/import?k=list")
    _fill_batch(page)
    _read_list(page)
    _commit(page)

    sent = server.posted("/api/import/commit")
    assert sent["batch_name"] == f"CSV import {_today()}"
    assert (sent["product_type"], sent["batch_set_code"]) == ("bundle", "fdn")


def test_cancel_drops_the_preview_and_keeps_what_was_typed(opened):
    page, server = opened(url="/import?k=list")
    _read_list(page)
    page.click("[data-act=cancel]")

    assert page.locator("[data-act=commit]").count() == 0
    assert page.input_value("#text") == "1 Falkenrath Marauders (ISD) 141"
    assert "/api/import/commit" not in server.posts


def test_nothing_to_read_leaves_the_read_button_disabled(opened):
    page, _ = opened(url="/import?k=list")
    assert page.locator("[data-act=read]").is_disabled()
    page.fill("#text", "1 Bolt")
    assert page.locator("[data-act=read]").is_enabled()


# -- the by-number tab -------------------------------------------------------------------


def test_enter_moves_from_number_to_set_then_adds_and_keeps_rarity_set_and_foil(opened):
    page, _ = opened(url="/import?k=ids")
    page.select_option("#qr", "M")
    page.check("#qfoil")
    page.fill("#qcn", "141")
    page.press("#qcn", "Enter")
    assert page.evaluate("document.activeElement.id") == "qset"
    page.keyboard.type("isd")
    page.keyboard.press("Enter")

    assert page.evaluate("document.activeElement.id") == "qcn"
    assert (page.input_value("#qcn"), page.input_value("#qset"), page.input_value("#qr")) == (
        "", "isd", "M")
    assert page.is_checked("#qfoil")
    assert page.locator(".entries .chip").inner_text() == "M 141 ISD F ✕"
    assert page.inner_text("[data-act=read]") == "Find 1 card"


def test_an_entry_can_be_removed(opened):
    page, _ = opened(url="/import?k=ids")
    _add_id(page, "141")
    _add_id(page, "61")
    page.locator(".entries .chip").first.click()

    assert page.locator(".entries .chip").all_inner_texts() == ["C 61 ISD ✕"]


def test_a_rarity_that_does_not_match_warns_and_foil_changes_in_the_preview(opened):
    page, server = opened(Server(commit={"added": 1, "failed": 0, "batch_id": 3}),
                          url="/import?k=ids")
    _add_id(page, "141", rarity="C")
    page.click("[data-act=read]")
    row = _row(page, "Falkenrath Marauders")
    assert "Expected common, got rare" in row.inner_text()
    row.locator("[data-act=foil]").click()
    assert "foil" in row.inner_text()
    _commit(page)

    assert [c["foil"] for c in server.posted("/api/ingest-ids/commit")["cards"]] == [True]


def test_a_found_line_can_be_removed_from_the_preview(opened):
    page, server = opened(Server(commit={"added": 1, "failed": 0, "batch_id": 3}),
                          url="/import?k=ids")
    _read_ids(page, "141", "61")
    _row(page, "Laboratory Maniac").locator("[data-act=drop]").click()
    _commit(page)

    assert [c["printing_id"] for c in server.posted("/api/ingest-ids/commit")["cards"]] == ["p141"]


def test_the_condition_and_batch_reach_the_number_commit(opened):
    page, server = opened(Server(commit={"added": 1, "failed": 0, "batch_id": 3}),
                          url="/import?k=ids")
    page.select_option("#cond", "Heavily Played")
    _fill_batch(page)
    _read_ids(page)
    _commit(page)

    sent = server.posted("/api/ingest-ids/commit")
    assert (sent["condition"], sent["source"]) == ("Heavily Played", "manual_id")
    assert sent["batch_name"] == f"Manual ID import {_today()}"
    assert (sent["product_type"], sent["batch_set_code"]) == ("bundle", "fdn")


def test_a_number_not_found_says_so_and_an_unknown_set_keeps_its_reason(opened):
    page, _ = opened(url="/import?k=ids")
    _add_id(page, "999", rarity="C")
    _add_id(page, "1", set_code="zzz")
    page.click("[data-act=read]")
    page.wait_for_selector("[data-act=commit]")

    assert "No common numbered 999 in ISD" in _row(page, "999").inner_text()
    assert "Unknown set code 'zzz'" in _row(page, "ZZZ").inner_text()
    assert page.locator("[data-act=commit]").is_disabled()


def test_a_number_commit_empties_the_entry_list(opened):
    page, _ = opened(Server(commit={"added": 1, "failed": 0, "batch_id": 3}), url="/import?k=ids")
    _read_ids(page)
    _commit(page)

    assert page.locator(".entries .chip").count() == 0


# -- corrections -------------------------------------------------------------------------


def _pick_found(page, row):
    row.locator("[data-act=find]").click()
    page.locator(".sheet input").fill("chosen")
    page.locator(".sheet .ac-item").first.click()
    page.wait_for_selector(".sheet", state="detached")


def _open_with_a_missing_line(opened, tab, commit=None):
    """A read preview on `tab` holding one found and one not-found line."""
    if tab == "order":
        server = Server([_order("NEW-1", "new", items=[_item(), NOT_FOUND])], commit)
        page, _ = opened(server)
        _read_order(page)
        return page, server, "Missing Card"
    server = Server(commit=commit or {"cards_added": 2, "cards_skipped": 0, "errors": [],
                                      "added": 1, "failed": 0, "batch_id": 12})
    page, _ = opened(server, url=f"/import?k={tab}")
    if tab == "list":
        _read_list(page)
        return page, server, "Lost Card"
    _read_ids(page, "141", "999")
    return page, server, "999"


def _sent_printings(server, tab):
    if tab == "order":
        return [i["printing_id"] for i in server.posted("/api/order/commit")["orders"][0]["items"]]
    path = {"list": "/api/import/commit", "ids": "/api/ingest-ids/commit"}[tab]
    return [c["printing_id"] for c in server.posted(path)["cards"]]


FIRST = {"order": "p161", "list": "p141", "ids": "p141"}


@pytest.mark.parametrize("tab", ["order", "list", "ids"])
def test_find_puts_the_chosen_printing_in_the_commit(opened, tab):
    page, server, missing = _open_with_a_missing_line(opened, tab)
    before = page.inner_text(".counts")
    _pick_found(page, _row(page, missing))

    chosen = _row(page, "Chosen Card")
    chosen.wait_for()
    assert "ISD #61" in chosen.inner_text() and "corrected" in chosen.inner_text()
    assert "not found" in before and "not found" not in page.inner_text(".counts")
    _commit(page)
    assert _sent_printings(server, tab) == [FIRST[tab], "p-found"]


@pytest.mark.parametrize("tab", ["order", "list", "ids"])
def test_leave_out_keeps_the_line_out_and_put_back_restores_it(opened, tab):
    page, server, missing = _open_with_a_missing_line(opened, tab)
    row = _row(page, missing)
    row.locator("[data-act=leaveout]").click()
    page.wait_for_selector("#preview .trow.out")
    assert "not found" not in page.inner_text(".counts")
    _row(page, missing).locator("[data-act=putback]").click()
    page.wait_for_selector("#preview .trow.out", state="detached")
    assert "1 not found" in page.inner_text(".counts")

    _row(page, missing).locator("[data-act=leaveout]").click()
    page.wait_for_selector("#preview .trow.out")
    _commit(page)
    assert _sent_printings(server, tab) == [FIRST[tab]]


def test_an_order_correction_is_resolved_again_and_shows_what_it_changes(opened):
    server = Server([_order("CHG-1", "changed", [QTY_DIFF], items=[NOT_FOUND])])
    page, _ = opened(server)
    _read_order(page)
    _pick_found(page, _row(page, "Missing Card"))
    page.wait_for_function("document.querySelector('.diffs').textContent.includes('Chosen Card')")

    assert server.posted("/api/order/resolve")["corrections"] == [
        {"order": 0, "index": 0, "printing_id": "p-found"}]


def test_a_refused_correction_is_not_taken_as_made(opened):
    server = Server([_order("A-1", "new", items=[NOT_FOUND])])
    page, _ = opened(server)
    _read_order(page)
    server.refuse["/api/order/resolve"] = (400, {"error": "not now"})

    _row(page, "Missing Card").locator("[data-act=leaveout]").click()

    page.wait_for_selector(".fail")
    assert page.locator(".trow.out").count() == 0
    assert _row(page, "Missing Card").locator("[data-act=leaveout]").is_enabled()


def test_nothing_drops_a_commit_in_flight(opened):
    server = Server([_order("A-1", "new", items=[NOT_FOUND])])
    page, _ = opened(server)
    _read_order(page)
    server.hold.add("/api/order/commit")

    page.click("[data-act=commit]")

    for act in ("commit", "cancel", "find", "leaveout"):
        assert page.locator(f"#preview [data-act={act}]").is_disabled(), act
    page.click("[data-tab=list]")
    assert page.get_attribute("[data-tab=order]", "aria-selected") == "true"
    server.held[0].fulfill(content_type="application/json", body=json.dumps(SUMMARY))
    page.wait_for_selector(".done")


# -- destinations -------------------------------------------------------------------------

DESTINATIONS = [("deck:3", "sideboard"), ("binder:5", None), ("box:6", None)]


@pytest.mark.parametrize("tab", ["order", "list", "ids"])
@pytest.mark.parametrize("target,zone", DESTINATIONS)
def test_a_deck_zone_binder_and_box_reach_the_commit(opened, tab, target, zone):
    page, server, _ = _open_with_a_missing_line(opened, tab)
    page.select_option("#dest", target)
    if zone:
        page.click(f"[data-zone={zone}]")
    else:
        assert page.locator("[data-zone]").count() == 0
    _commit(page)

    path = {"order": "/api/order/commit", "list": "/api/import/commit",
            "ids": "/api/ingest-ids/commit"}[tab]
    sent = server.posted(path)
    assert sent["assign_target"] == target
    assert sent.get("assign_zone") == zone


def test_the_destinations_are_the_decks_binders_and_boxes(opened):
    page, _, _ = _open_with_a_missing_line(opened, "list")

    assert page.locator("#dest option").all_inner_texts() == [
        "The collection only", "Burn", "Trades", "Bulk"]
    page.select_option("#dest", "deck:3")
    assert page.locator("[data-zone]").all_inner_texts() == ["Main", "Side", "Commander"]


# -- links, failures, addresses ----------------------------------------------------------


def _links(page):
    return [(a.inner_text(), a.get_attribute("href")) for a in page.locator(".done .links a").all()]


@pytest.mark.parametrize("tab", ["list", "ids"])
def test_after_a_commit_the_batch_link_opens_the_batch(opened, tab):
    page, _, _ = _open_with_a_missing_line(opened, tab)
    _commit(page)

    assert _links(page) == [("Open the batch →", "/batches/12")]


def test_one_order_links_to_it_and_to_all_orders(parsed):
    page, _ = parsed([_order("NEW-1", "new")])
    _commit(page)

    assert _links(page) == [("Open the order →", "/orders/7"), ("All orders", "/orders")]


def test_several_orders_are_each_linked_by_seller(parsed):
    page, _ = parsed([_order("NEW-1", "new"), _order("NEW-2", "new")],
                     {**SUMMARY, "cards_added": 2, "orders_created": 2, "order_ids": [7, 8]})
    _commit(page)

    assert _links(page) == [("Alpha →", "/orders/7"), ("Beta →", "/orders/8"),
                            ("All orders", "/orders")]


def test_a_refusal_is_shown_in_the_preview_and_what_was_typed_stays(opened):
    server = Server(refuse={"/api/import/commit": (409, {"error": "deck is full"})})
    page, _ = opened(server, url="/import?k=list")
    _read_list(page)
    page.click("[data-act=commit]")
    page.wait_for_selector("#preview .fail")

    assert page.inner_text("#preview .fail") == "deck is full"
    assert page.input_value("#text") == "1 Falkenrath Marauders (ISD) 141"
    assert page.locator("[data-act=commit]").is_enabled()


def test_a_server_error_is_shown_in_the_preview(opened):
    server = Server(refuse={"/api/order/parse": (500, "boom")})
    page, _ = opened(server)
    page.fill("#text", "pasted")
    page.click("[data-act=read]")
    page.wait_for_selector("#preview .fail")

    assert "500" in page.inner_text("#preview .fail")
    assert page.input_value("#text") == "pasted"


def test_an_order_text_holding_no_order_is_said(opened):
    page, _ = opened()
    page.fill("#text", "nonsense")
    page.click("[data-act=read]")
    page.wait_for_selector("#preview .fail")

    assert page.inner_text("#preview .fail") == "No orders found in input."


@pytest.mark.parametrize("url,tab", [
    ("/import", "Order"), ("/import?k=list", "Card list"), ("/import?k=ids", "By number"),
    ("/ingestor-order", "Order"), ("/import-csv", "Card list"), ("/ingestor-ids", "By number"),
])
def test_each_address_opens_its_own_tab(opened, url, tab):
    page, _ = opened(url=url)

    assert page.locator(".tabs [aria-selected=true]").inner_text() == tab


def test_a_tab_names_itself_in_the_address(opened):
    page, _ = opened(url="/import-csv")
    page.click("[data-tab=ids]")

    assert page.evaluate("location.pathname + location.search") == "/import?k=ids"
    assert page.locator("#qcn").count() == 1
    assert parse_qs(urlparse(page.url).query) == {"k": ["ids"]}


# -- built from the shared parts ---------------------------------------------------------


def test_the_page_is_built_from_the_shared_parts(opened):
    page, _ = opened()
    html = (STATIC / "import.html").read_text()

    assert re.findall(r'<link[^>]*rel="stylesheet"[^>]*href="([^"]+)"', html) == [
        "/static/tokens.css", "/static/vendor/mana-font/mana.min.css", "/static/components.css"]
    assert len(re.findall(r"<style>", html)) == 1
    assert [f for f in lint(STATIC) if f.file == "import.html"] == []
    page.wait_for_selector(".site nav a")
    # The mockup marks no header link as current.
    assert page.locator(".site nav a[aria-current]").count() == 0
    assert page.locator("select:not(#fmt)").count() == 0


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_the_page_takes_the_stored_theme(opened, theme):
    page, _ = opened(theme=theme)
    tokens = (STATIC / "tokens.css").read_text()
    block = tokens.split(f'[data-theme="{theme}"] {{', 1)[1]
    bg = re.search(r"--bg:\s*#([0-9a-fA-F]{6})", block)[1]
    rgb = ", ".join(str(int(bg[i:i + 2], 16)) for i in (0, 2, 4))

    assert page.evaluate("getComputedStyle(document.body).backgroundColor") == f"rgb({rgb})"


@pytest.mark.parametrize("tab", ["order", "list", "ids"])
def test_the_quantity_starts_at_one_place_on_a_found_and_a_not_found_line(opened, tab):
    page, _, missing = _open_with_a_missing_line(opened, tab)
    # import.html loads decks/binders/boxes in the background and calls renderPreview() again
    # when they arrive, replacing #preview; #dest appears once that redraw has settled.
    expect(page.locator("#dest")).to_be_visible()
    expect(_row(page, missing).locator(".c-qty")).to_be_visible()
    expect(_rows(page).first.locator(".c-qty")).to_be_visible()
    lefts = _rows(page).evaluate_all("""(rows, missing) => {
        const miss = rows.find(r => r.textContent.includes(missing));
        return [miss.querySelector('.c-qty').getBoundingClientRect().x,
                rows[0].querySelector('.c-qty').getBoundingClientRect().x];
    }""", missing)

    assert lefts[0] == lefts[1]


@pytest.mark.parametrize("tab", ["order", "list", "ids"])
def test_a_phone_has_no_sideways_scroll_and_a_rows_count_is_on_its_art(opened, tab):
    page, _, missing = _open_with_a_missing_line_phone(opened, tab)

    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert page.locator(".ihead .btn:visible").count() == 0
    for row in [_row(page, missing), _rows(page).first]:
        assert not row.locator(".c-qty").is_visible()
        count = int(row.locator(".c-qty").text_content().rstrip("×"))
        assert row.locator(".thumb .q").all_text_contents() == ([f"{count}×"] if count > 1 else [])
        assert row.inner_text().count("$") <= 1


def _open_with_a_missing_line_phone(opened, tab):
    def small(server=None, url="/import"):
        return opened(server, url, viewport={"width": 390, "height": 844}, has_touch=True)

    return _open_with_a_missing_line(small, tab)


# -- through the real server ------------------------------------------------------------


@pytest.mark.parametrize("path", ["/import", "/ingestor-order", "/ingestor-ids", "/import-csv"])
def test_each_address_serves_the_page(server, path):  # noqa: F811
    status, html = _get(server, path)

    assert status == 200
    assert "<title>Import" in html


def _call(db_path, method, body):
    handler = bare_handler()
    handler.db_path = db_path
    out = []
    handler._send_json = lambda obj, status=200: out.append((status, obj))
    handler._read_json_body = lambda: body
    getattr(handler, method)()
    return out[0]


@pytest.fixture
def stored(tmp_path):
    """A database holding one order, and that order's text as resolve takes it."""
    path = str(tmp_path / "c.sqlite")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    conn.execute("INSERT INTO cards (oracle_id, name) VALUES ('o1', 'Local Card')")
    conn.execute("INSERT INTO cards (oracle_id, name) VALUES ('o2', 'Other Card')")
    for pid, oid, cn in (("p1", "o1", "1"), ("p2", "o2", "2")):
        conn.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number,"
                     " rarity) VALUES (?, ?, 'tst', ?, 'R')", (pid, oid, cn))
    conn.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number,"
                 " rarity, flavor_name) VALUES ('p3', 'o2', 'tst', '3', 'R', 'Alternate Name')")
    conn.commit()
    conn.close()
    text = ("Order Number 1234ABCD-5678EF-90AB1\nSold by Seller\n"
            "Order Date: December 4, 2026\n")
    orders = [{
        "order_number": "O-1", "seller_name": "Seller", "source": "tcgplayer",
        "subtotal": 3.0, "shipping": 0.0, "tax": 0.0, "total": 3.0,
        "items": [{"card_name": n, "set_hint": "Test Set", "condition": "Near Mint",
                   "foil": False, "quantity": 1, "price": 1.5} for n in ("Local Card", "Nope")],
    }]
    status, resolved = _call(path, "_api_order_resolve", {"orders": orders})
    assert status == 200
    assert _call(path, "_api_order_commit", {"orders": resolved})[0] == 200
    return path, orders, text


def test_a_correction_gives_the_state_and_differences_import_order_gives(stored, monkeypatch):
    path, orders, _ = stored
    correction = [{"order": 0, "index": 1, "printing_id": "p2"}]
    status, page = _call(path, "_api_order_resolve", {"orders": orders, "corrections": correction})
    assert status == 200
    monkeypatch.setattr(mcp_imports.ingest, "parse_orders", lambda data: copy.deepcopy(orders))
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    tool = mcp_imports.import_order(conn, "t", {"text": "x", "corrections": correction})["orders"]
    conn.close()

    assert page[0]["import_state"] == tool[0]["import_state"] == "changed"
    assert page[0]["differences"] == tool[0]["differences"]
    assert page[0]["items"][1]["card_name"] == "Other Card"


def test_a_correction_to_an_alternate_name_printing_answers_with_that_name(stored):
    path, orders, _ = stored
    correction = [{"order": 0, "index": 1, "printing_id": "p3"}]

    status, page = _call(path, "_api_order_resolve", {"orders": orders, "corrections": correction})

    assert status == 200
    assert page[0]["items"][1]["card_name"] == "Alternate Name"


@pytest.mark.parametrize("correction", [
    {"order": 9, "index": 0, "printing_id": None},
    {"order": 0, "index": 9, "printing_id": None},
    {"order": 0, "index": 0, "printing_id": "nope"},
])
def test_a_correction_naming_nothing_is_refused(stored, correction):
    path, orders, _ = stored
    status, answer = _call(
        path, "_api_order_resolve", {"orders": orders, "corrections": [correction]})

    assert status == 400, answer


def test_a_ticked_order_with_every_line_left_out_is_not_called_unticked(parsed):
    page, server = parsed([_order("A-1", "new", items=[NOT_FOUND]), _order("A-2", "new")])
    page.locator("#preview [data-act=leaveout]").click()
    page.wait_for_selector("#preview .trow.out")
    _commit(page)

    assert [o["order_number"] for o in server.posted("/api/order/commit")["orders"]] == ["A-2"]
    assert "1 order left out: every line was left out." in page.inner_text(".done")
    assert "not ticked" not in page.inner_text(".done")


@pytest.mark.parametrize("tab,sent", [("order", "first\nsecond"), ("list", "first")])
def test_files_dropped_on_the_drop_zone_are_read_as_chosen_ones_are(opened, tab, sent):
    page, server = opened(url=f"/import?k={tab}")
    dropped = page.evaluate_handle("""() => {
        const data = new DataTransfer();
        data.items.add(new File(['first'], 'a.txt'));
        data.items.add(new File(['second'], 'b.txt'));
        return data;
    }""")
    page.dispatch_event("#drop", "drop", {"dataTransfer": dropped})
    page.wait_for_function("document.querySelector('#text').value !== ''")

    assert page.input_value("#text") == sent
