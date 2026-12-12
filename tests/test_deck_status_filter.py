"""The deck page filters its list by status, as the cube page does.

The real `deck_builder.html` / `deck-builder.js` in Chromium, with `page.route`
answering from the real handler over a database built here: a deck that plans
Lightning Bolt and holds no copy of it, and holds a Grizzly Bears it does not plan.

To run: uv run pytest tests/test_deck_status_filter.py -v
"""

import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.models import (
    DECK_STATE_CONSTRUCTED,
    DECK_STATE_IDEA,
    DeckRepository,
)
from mtg_collector.db.schema import init_db
from mtg_collector.tenancy import SingleTenantResolver, bind
from tests.legacy_handler import bare_handler

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
NOW = "2025-01-01T00:00:00.000Z"
_STATES = {"constructed": DECK_STATE_CONSTRUCTED, "idea": DECK_STATE_IDEA}


def _card(conn, pid, name, type_line):
    conn.execute(
        "INSERT INTO cards (oracle_id, name, mana_cost, type_line, colors, color_identity) "
        "VALUES (?, ?, '{R}', ?, '[\"R\"]', '[\"R\"]')", (f"o-{pid}", name, type_line))
    conn.execute(
        "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes) "
        "VALUES (?, ?, 'tst', ?, 'common', '[\"nonfoil\"]')", (pid, f"o-{pid}", pid))


def _own(conn, pid):
    return conn.execute(
        "INSERT INTO collection (printing_id, finish, acquired_at, source, status) "
        "VALUES (?, 'nonfoil', ?, 'manual', 'owned')", (pid, NOW)).lastrowid


def _build(path, state, planned, pack):
    """Deck 1 holds one Grizzly Bears; `planned` maps printing id to planned quantity.
    A `pack` is a cube's, and holds a Swamp too."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    _card(conn, "bolt", "Lightning Bolt", "Instant")
    _card(conn, "bears", "Grizzly Bears", "Creature")
    _card(conn, "shock", "Shock", "Instant")
    conn.execute("INSERT INTO decks (id, name, state_id, created_at, updated_at) "
                 "VALUES (1, 'Burn', ?, ?, ?)", (_STATES[state], NOW, NOW))
    repo = DeckRepository(conn)
    repo.add_cards(1, [_own(conn, "bears")])
    # A second printing of Lightning Bolt, for a line planned as two.
    conn.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes) "
                 "VALUES ('bolt2', 'o-bolt', 'tst', 'bolt2', 'common', '[\"nonfoil\"]')")
    if pack:
        _card(conn, "swamp", "Swamp", "Basic Land — Swamp")
        repo.add_cards(1, [_own(conn, "swamp")])
        conn.execute("INSERT INTO cubes (id, name, created_at, updated_at) VALUES (1, 'C', ?, ?)", (NOW, NOW))
        conn.execute("INSERT INTO cube_packs (deck_id, cube_id) VALUES (1, 1)")
    if planned:
        repo.set_expected_cards(
            1, [{"printing_id": p, "quantity": q, "finish": "nonfoil"} for p, q in planned.items()])
    conn.commit()
    conn.close()


def _api(db_path, url, post=None):
    """What the real handler answers for a deck read, or a quantity change."""
    sent = {}
    def get_conn():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    parts = url.path.strip("/").split("/")
    deck_id = int(parts[2])
    with bind(SingleTenantResolver().resolve(None)):
        handler = bare_handler()
        handler._get_conn = get_conn
        handler._send_json = lambda data, status=200: sent.update(data=data, status=status)
        if parts[1] == "deck-builder":
            handler._api_builder_get(deck_id)
        elif post is not None and parts[3] == "expected":
            handler._api_deck_expected_set(deck_id, post)
        elif post is not None:
            handler._api_deck_adjust_quantity(deck_id, post)
        elif parts[3] == "cards":
            handler._api_deck_cards(deck_id, parse_qs(url.query))
        elif parts[3] == "expected":
            handler._api_deck_expected_get(deck_id)
        else:
            handler._api_deck_completeness(deck_id)
    return sent["status"], json.dumps(sent["data"])


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def open_deck(browser, tmp_path):
    contexts, errors = [], []

    def open_(state="constructed", planned={"bolt": 1}, view="list", pack=False):
        db = str(tmp_path / "deck.sqlite")
        _build(db, state, planned, pack)

        def fulfill(route):
            url = urlparse(route.request.url)
            if url.path.startswith("/api/"):
                post = route.request.post_data
                status, body = _api(db, url, json.loads(post) if post else None)
                route.fulfill(status=status, content_type="application/json", body=body)
                return
            file = (STATIC / "deck_builder.html" if url.path == "/decks/1"
                    else STATIC / url.path.removeprefix("/static/"))
            if not file.is_file():
                route.fulfill(status=404, body="")
                return
            route.fulfill(status=200, body=file.read_bytes(),
                          content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"))

        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        contexts.append(ctx)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", fulfill)
        page.add_init_script(f"localStorage.setItem('deckDetailView', '{view}')")
        page.goto("https://deck.test/decks/1")
        page.wait_for_selector("#filter-status")
        return page

    yield open_
    for ctx in contexts:
        ctx.close()
    assert not errors, errors


def _names(page, view="list"):
    selector = "#type-groups .card-row .card-name" if view == "list" else "#deck-grid .grid-card-name"
    return sorted(n.strip().removeprefix("0x") for n in page.locator(selector).all_inner_texts())


def _choose(page, status):
    page.locator("#filter-status").select_option(status)


@pytest.mark.parametrize("state", ["constructed", "idea"])
def test_short_leaves_the_planned_card_and_not_on_list_the_extra_copy(open_deck, state):
    page = open_deck(state)
    assert _names(page) == ["Grizzly Bears", "Lightning Bolt"]
    _choose(page, "short")
    assert _names(page) == ["Lightning Bolt"]
    _choose(page, "not-on-list")
    assert _names(page) == ["Grizzly Bears"]
    _choose(page, "all")
    assert _names(page) == ["Grizzly Bears", "Lightning Bolt"]


def test_the_status_filter_offers_the_cube_pages_values_and_labels(open_deck):
    page = open_deck()
    assert page.locator("#filter-status option").evaluate_all(
        "os => os.map(o => [o.value, o.textContent])") == [
            ["all", "All"], ["short", "Short"], ["to-buy", "To buy"],
            ["not-on-list", "Not on list"], ["held", "Held"]]


def test_to_buy_leaves_out_a_short_line_with_a_free_copy_in_the_collection(open_deck, tmp_path):
    page = open_deck(planned={"bolt": 1, "shock": 1})
    conn = sqlite3.connect(tmp_path / "deck.sqlite")
    _own(conn, "shock")
    conn.commit()
    conn.close()
    page.reload()
    page.wait_for_selector("#filter-status")
    _choose(page, "to-buy")
    assert _names(page) == ["Lightning Bolt"]
    _choose(page, "short")
    assert _names(page) == ["Lightning Bolt", "Shock"]


def test_held_leaves_the_lines_the_deck_holds_in_full(open_deck):
    page = open_deck(planned={"bolt": 1, "bears": 1})
    _choose(page, "held")
    assert _names(page) == ["Grizzly Bears"]


def test_a_deck_with_no_plan_shows_every_copy_as_held_and_none_short(open_deck):
    page = open_deck(planned=None)
    _choose(page, "held")
    assert _names(page) == ["Grizzly Bears"]
    for status in ["short", "to-buy", "not-on-list"]:
        _choose(page, status)
        assert _names(page) == [], status
        assert page.locator("#type-groups .empty-state p").inner_text() == "No matching cards yet."


@pytest.mark.parametrize("view, container", [("list", "#type-groups"), ("grid", "#deck-grid")])
def test_a_filter_that_hides_every_card_offers_them_all_back(open_deck, view, container):
    page = open_deck(planned=None, view=view)
    _choose(page, "short")
    state = page.locator(f"{container} .empty-state")
    assert state.locator("p").inner_text() == "No matching cards yet."
    state.get_by_role("button", name="Clear filters").click()
    assert page.locator("#filter-status").input_value() == "all"
    assert _names(page, view) == ["Grizzly Bears"]


def test_a_deck_holding_only_unlisted_copies_is_not_called_empty(open_deck):
    page = open_deck(planned={"bolt": 1})
    _choose(page, "not-on-list")
    assert _names(page) == ["Grizzly Bears"]
    assert page.locator("#type-groups .empty-state").count() == 0


def test_the_grid_view_narrows_the_same_way(open_deck):
    page = open_deck(view="grid")
    assert _names(page, "grid") == ["Grizzly Bears", "Lightning Bolt"]
    _choose(page, "short")
    assert _names(page, "grid") == ["Lightning Bolt"]
    _choose(page, "not-on-list")
    assert _names(page, "grid") == ["Grizzly Bears"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_the_choice_is_kept_when_the_deck_is_read_again(open_deck):
    page = open_deck("idea")
    _choose(page, "short")
    with page.expect_response(lambda r: urlparse(r.url).path == "/api/deck-builder/1"):
        page.locator('#type-groups .qty-btn[data-delta="1"]').dispatch_event("click")
    page.wait_for_selector('#type-groups .qty-count:has-text("2")')
    assert page.locator("#filter-status").input_value() == "short"
    assert _names(page) == ["Lightning Bolt"]


def _order(tmp_path, pid):
    """An ordered copy of a printing, assigned to the deck as an order commit does."""
    conn = sqlite3.connect(tmp_path / "deck.sqlite")
    conn.row_factory = sqlite3.Row
    copy_id = _own(conn, pid)
    conn.execute("UPDATE collection SET status = 'ordered' WHERE id = ?", (copy_id,))
    DeckRepository(conn).add_cards(1, [copy_id])
    conn.commit()
    conn.close()


@pytest.mark.parametrize("planned, under_all, not_on_list", [
    ({"bolt": 1}, ["Grizzly Bears", "Lightning Bolt", "Shock"], ["Grizzly Bears", "Shock"]),
    ({"bolt": 1, "shock": 1}, ["Grizzly Bears", "Lightning Bolt", "Shock"], ["Grizzly Bears"]),
])
def test_an_ordered_copy_is_listed_once_on_or_off_the_plan(open_deck, tmp_path, planned, under_all, not_on_list):
    page = open_deck(planned=planned)
    _order(tmp_path, "shock")
    page.reload()
    page.wait_for_selector("#filter-status")
    assert _names(page) == under_all
    _choose(page, "not-on-list")
    assert _names(page) == not_on_list


def test_a_line_planned_as_two_printings_says_its_shortfall_once(open_deck):
    page = open_deck("idea", planned={"bolt": 1, "bolt2": 1})
    _choose(page, "short")
    assert _names(page) == ["Lightning Bolt", "Lightning Bolt"]
    assert page.locator("#type-groups .line-badge").all_inner_texts() == ["to buy 2", "short 2"]


def test_a_clicked_tile_opens_its_own_card_after_filtering_and_sectioning(open_deck):
    page = open_deck(view="grid", planned={"bolt": 1, "swamp": 1}, pack=True)
    page.locator("#deck-grid .basics-toggle").click()
    assert _names(page, "grid") == ["Grizzly Bears", "Lightning Bolt", "Swamp"]
    for status, name in [("all", "Grizzly Bears"), ("all", "Swamp"), ("held", "Swamp"), ("short", "Lightning Bolt"),
                         ("not-on-list", "Grizzly Bears")]:
        _choose(page, status)
        page.locator(f'#deck-grid .grid-card:has-text("{name}") .grid-card-img').click()
        modal = page.locator(".card-modal-overlay")
        modal.wait_for()
        assert name in modal.inner_text(), (status, name)
        page.keyboard.press("Escape")
        modal.wait_for(state="hidden")


def test_an_imported_list_is_filtered_at_once(open_deck):
    page = open_deck(planned=None)
    page.locator("#btn-import-expected").click()
    page.locator("#f-expected-list").fill("1 Shock (TST) shock")
    page.locator("#btn-import-expected-confirm").click()
    page.wait_for_selector("#type-groups .line-badge")
    _choose(page, "short")
    assert _names(page) == ["Shock"]
