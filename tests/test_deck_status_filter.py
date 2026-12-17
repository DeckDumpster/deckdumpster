"""The deck page filters its list by status, as the cube page does.

The real `deck_builder.html` / `deck-builder.js` in Chromium, with `page.route`
answering from the real handler over a database built here: a deck that plans
Lightning Bolt and holds no copy of it, and holds a Grizzly Bears it does not plan.

To run: uv run pytest tests/test_deck_status_filter.py -v
"""

import io
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.cli.page_routes import match_page_route
from mtg_collector.db.models import (
    DECK_STATE_CONSTRUCTED,
    DECK_STATE_IDEA,
    DECK_STATE_READY,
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


def _api(db_path, url, method="GET", post=None):
    """What the real handler answers for a request the page makes."""
    sent = {}

    def get_conn():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    with bind(SingleTenantResolver().resolve(None)):
        handler = bare_handler()
        handler.db_path = db_path
        handler._get_conn = get_conn
        handler.path = url.path + (f"?{url.query}" if url.query else "")
        raw = (post or "").encode()
        handler.headers = {"Content-Length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        handler._send_json = lambda data, status=200: sent.update(data=data, status=status)
        getattr(handler, f"do_{method}")()
    return sent["status"], json.dumps(sent["data"])


def _fulfill(db, route):
    """Pages and their assets from disk, /api from the real handler."""
    url = urlparse(route.request.url)
    if url.path.startswith("/api/"):
        status, body = _api(db, url, route.request.method, route.request.post_data)
        route.fulfill(status=status, content_type="application/json", body=body)
        return
    name = url.path.removeprefix("/static/")
    if url.path.startswith("/decks/"):
        name = "deck_builder.html"
    elif url.path.split("/")[1] == "deck-builder":
        name = "builder.html"
    file = STATIC / name.lstrip("/")
    if not file.is_file():
        route.fulfill(status=404, body="")
        return
    route.fulfill(status=200, body=file.read_bytes(),
                  content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"))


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

        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        contexts.append(ctx)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", lambda route: _fulfill(db, route))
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


# -- the builder: /deck-builder and /deck-builder/:id (sp-55jrnr) -----------------------

#: name, type line, rules text, cost, mana value, colour identity
_WALK_CARDS = {
    "arbiter": ("Grand Arbiter", "Legendary Creature — Human Advisor", "", "{2}{W}{U}", 4, "WU"),
    "brago": ("Brago", "Legendary Creature — Spirit", "Flying", "{2}{W}{U}", 4, "WU"),
    "olivia": ("Olivia", "Legendary Creature — Vampire", "Flying", "{2}{B}{R}", 4, "BR"),
    "ring": ("Sol Ring", "Artifact", "{T}: Add {C}{C}.", "{1}", 1, ""),
    "stone": ("Mind Stone", "Artifact", "{T}: Add {C}.", "{2}", 2, ""),
    "bolt": ("Lightning Bolt", "Instant", "Lightning Bolt deals 3 damage to any target.", "{R}", 1, "R"),
    "wrath": ("Wrath of God", "Sorcery", "Destroy all creatures.", "{2}{W}{W}", 4, "W"),
    "counter": ("Counterspell", "Instant", "Counter target spell.", "{U}{U}", 2, "U"),
    "swords": ("Swords to Plowshares", "Instant", "Exile target creature.", "{W}", 1, "W"),
    "ponder": ("Ponder", "Sorcery", "Draw a card.", "{U}", 1, "U"),
    "study": ("Rhystic Study", "Enchantment", "Draw a card.", "{2}{U}", 3, "U"),
    "plains": ("Plains", "Basic Land — Plains", "", "", 0, "W"),
}


def _build_walk(path):
    """Owned white-blue and black-red commanders, a few spells, and Swords in another deck."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    for pid, (name, type_line, text, cost, cmc, colors) in _WALK_CARDS.items():
        identity = json.dumps(list(colors))
        conn.execute(
            "INSERT INTO cards (oracle_id, name, type_line, oracle_text, mana_cost, cmc, colors,"
            " color_identity) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (f"o-{pid}", name, type_line, text, cost, cmc, identity, identity))
        for printing in [pid] + (["counter2"] if pid == "counter" else []):
            conn.execute(
                "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity,"
                " finishes, card_name) VALUES (?, ?, 'tst', ?, 'common', '[\"nonfoil\"]', ?)",
                (printing, f"o-{pid}", printing, name))
    for pid in ["arbiter", "brago", "olivia", "ring", "stone", "bolt", "wrath", "counter", "ponder"]:
        _own(conn, pid)
    conn.execute("INSERT INTO decks (id, name, state_id, created_at, updated_at) "
                 "VALUES (1, 'Blight Curse', ?, ?, ?)", (DECK_STATE_CONSTRUCTED, NOW, NOW))
    DeckRepository(conn).add_cards(1, [_own(conn, "swords")])
    conn.commit()
    conn.close()


def test_the_builder_starts_a_commander_deck_and_plans_it(browser, tmp_path):
    db = str(tmp_path / "walk.sqlite")
    _build_walk(db)
    errors = []
    ctx = browser.new_context(viewport={"width": 1280, "height": 900},
                              permissions=["clipboard-read", "clipboard-write"])
    page = ctx.new_page()
    page.set_default_timeout(5000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", lambda route: _fulfill(db, route))

    def see(text, within="body"):
        page.locator(within).filter(has_text=text).first.wait_for()

    def names(group=None):
        inside = f"#g-{group} ~ .trow" if group else "#table .trow"
        return sorted(page.locator(f"{inside} .nm").all_inner_texts())

    def row(name):
        return page.locator(f'#table .trow:has(.face:text-is("{name}"))')

    def menu(item):
        page.get_by_role("button", name="More", exact=True).click()
        page.get_by_role("menuitem", name=item).click()

    def add(name):
        page.locator("#q").fill(name)
        # The gaps panel offers the same button once the card fills one, so ask the hits.
        page.get_by_label("Add to the deck").get_by_role("button", name=f"Add {name}").click()

    def dismiss():
        page.get_by_role("button", name="Dismiss").click()

    try:
        # Starting: the commanders owned, narrowed by colours and type.
        page.goto("https://deck.test/deck-builder")
        see("Grand Arbiter", "#cgrid")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.set_viewport_size({"width": 1280, "height": 900})
        page.locator("#cq").fill("c:uw")
        page.wait_for_function("document.querySelectorAll('.cpick').length === 2")
        page.locator("#cq").fill("c:wu t:advisor")
        page.wait_for_function("document.querySelectorAll('.cpick').length === 1")
        see("Grand Arbiter", "#cgrid")
        assert page.locator("#cname").input_value() == "Grand Arbiter’s deck"
        page.locator("#cname").fill("Arbiter control")
        page.get_by_role("button", name="Create with Grand Arbiter").click()
        see("Arbiter control")
        see("1 of 100", "#phead")

        # A card from the search box takes a free copy; the template counts it.
        see("0 / 10", '.tmpl[data-cat="ramp"]')
        add("Sol Ring")
        see("1 / 10", '.tmpl[data-cat="ramp"]')
        see("9 short", "#g-ramp")
        see("Assigned", "#table")

        # The refusals, in words.
        add("Lightning Bolt")
        see("Lightning Bolt is red, outside Grand Arbiter’s white and blue.", "#refuse")
        dismiss()
        add("Sol Ring")
        see("Sol Ring is in the deck already. A Commander deck holds one of each card,"
            " basic lands aside.", "#refuse")
        dismiss()
        page.locator("#q").fill("")

        # A suggestion for a short category, and the curve.
        page.locator(".side").get_by_role("button", name="Add Mind Stone").click()
        see("2 / 10", '.tmpl[data-cat="ramp"]')
        assert "1 at 1, 1 at 2" in page.locator(".curve").get_attribute("aria-label")

        # Basic lands are one line, counted in Lands; the hundredth card is the last.
        page.get_by_role("button", name="Change…").click()
        page.locator('[data-basic="Plains"]').fill("97")
        page.get_by_role("button", name="Save").click()
        see("97 Plains", "#basics")
        see("97 / 38", '.tmpl[data-cat="lands"]')
        see("100 of 100", "#phead")
        assert "Plains" not in names()
        add("Wrath of God")
        see("The deck has 100 cards. Take one out first.", "#refuse")
        dismiss()
        page.locator("#q").fill("")

        # A category tapped in the panel is the search for it; a sheet changes a card's.
        page.locator('.tmpl[data-cat="ramp"]').click()
        assert page.locator("#q").input_value() == "cat:ramp"
        assert names() == ["Mind Stone", "Sol Ring"]
        page.locator('.tmpl[data-cat="ramp"]').click()
        row("Sol Ring").locator(".nm").click()
        page.locator("[data-setcat]").select_option("Card Advantage")
        see("1 / 12", '.tmpl[data-cat="draw"]')
        assert names("draw") == ["Sol Ring"]
        page.keyboard.press("Escape")

        # An expected list gives the other three standings a line can have.
        menu("Import an expected list…")
        page.locator("#f-list").fill("\n".join([
            "1 Counterspell (TST) counter", "1 Ponder (TST) ponder",
            "1 Swords to Plowshares (TST) swords", "1 Rhystic Study (TST) study",
            "1 Sol Ring (TST) ring", "1 Mind Stone (TST) stone", "5 Plains (TST) plains"]))
        page.get_by_role("button", name="Import", exact=True).click()
        see("Free copy", "#table")
        see("Free copy", '#table .trow:has-text("Counterspell")')
        see("In Blight Curse", '#table .trow:has-text("Swords to Plowshares")')
        see("To buy", '#table .trow:has-text("Rhystic Study")')
        see("Assigned", '#table .trow:has-text("Sol Ring")')

        row("Counterspell").get_by_role("button", name="Assign").click()
        see("Assigned", '#table .trow:has-text("Counterspell")')
        row("Swords to Plowshares").get_by_role("button", name="Take it").click()
        see("that deck is now short one", ".toast")
        see("Assigned", '#table .trow:has-text("Swords to Plowshares")')

        # Another printing of a planned card.
        row("Counterspell").locator(".nm").click()
        page.get_by_role("button", name="Another printing…").click()
        with page.expect_response(lambda r: r.url.endswith("/expected-cards/swap")):
            page.get_by_role("button", name="Test Set counter2").click()
        see("counter2", '#table .trow:has-text("Counterspell")')

        menu("Reassemble from my collection")
        see("Assigned", '#table .trow:has-text("Ponder")')

        menu("Copy a link to these cards")
        see("Copied a link", ".toast")
        assert "/collection?cards=" in page.evaluate("navigator.clipboard.readText()")

        menu("Add the expected cards to the collection…")
        see("to your collection", ".toast")
        see("Free copy", '#table .trow:has-text("Rhystic Study")')

        # Build from the collection; the deck is then constructed.
        page.locator("#phead").get_by_role("button", name="Assign").click()
        see("Constructed", "#phead")
        see("Assigned", '#table .trow:has-text("Rhystic Study")')

        # A column is where it is, whatever any cell holds.
        places = page.locator("#table .trow").evaluate_all(
            "rows => rows.map(r => [...r.children].map(c => Math.round(c.getBoundingClientRect().x)).join())")
        assert len(set(places)) == 1 and len(places) > 4, places

        # On a phone: no sideways scroll, ⋯ holds the header's actions, one value ends a row.
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert page.locator("#phead .actions button:visible, #phead .actions a:visible").all_inner_texts() == ["⋯"]
        page.get_by_role("button", name="More", exact=True).click()
        see("Open the deck", ".sheet")
        see("Deck details…", ".sheet")
        page.keyboard.press("Escape")
        shown = page.locator("#table .trow").evaluate_all(
            "rows => rows.map(r => [...r.children].filter(c => c.offsetParent).map(c => c.className))")
        assert all(cells == ["c-name", "c-bst ph"] for cells in shown), shown
    finally:
        ctx.close()
    assert not errors, errors


@pytest.fixture
def builder(browser, tmp_path):
    """The walk's database, and a page on the builder over it."""
    db = str(tmp_path / "walk.sqlite")
    _build_walk(db)
    errors = []
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    page.set_default_timeout(5000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", lambda route: _fulfill(db, route))
    yield db, page
    ctx.close()
    assert not errors, errors


def _call(db, method, path, body=None):
    status, answer = _api(db, urlparse(path), method, None if body is None else json.dumps(body))
    return status, json.loads(answer)


def _new_deck(db, **extra):
    status, made = _call(db, "POST", "/api/deck-builder", {"commander_oracle_id": "o-arbiter", **extra})
    assert status == 201, made
    return made["deck_id"]


def _line(db, deck, name):
    lines = _call(db, "GET", f"/api/deck-builder/{deck}/build")[1]["lines"]
    return next(line for line in lines if line["name"] == name)


def _sql(db, statement, *args):
    conn = sqlite3.connect(db)
    found = conn.execute(statement, args).fetchall()
    conn.commit()
    conn.close()
    return found


def _plan(db, deck, *lines):
    status, out = _call(db, "POST", f"/api/decks/{deck}/expected", {"decklist": "\n".join(lines)})
    assert status == 200, out


def test_the_table_and_the_colour_pips_sit_where_the_design_draws_them(builder):
    """The issue's images are matched to the pixel: the price column and the pips set every x after them."""
    db, page = builder
    deck = _new_deck(db)
    gap = """el => { const [a, b] = el.querySelectorAll('.ms');
        return Math.round(b.getBoundingClientRect().left - a.getBoundingClientRect().right); }"""
    page.goto("https://deck.test/deck-builder")
    assert page.locator('.cpick:has-text("Grand Arbiter") .ci').evaluate(gap) == 0
    page.goto(f"https://deck.test/deck-builder/{deck}")
    assert page.locator(".cmdhead .ci").evaluate(gap) == 2
    assert round(page.locator("#table .chead .c-price").bounding_box()["width"]) == 72


def test_a_phone_keeps_the_decks_name_on_one_line_without_scrolling_sideways(builder):
    db, page = builder
    deck = _new_deck(db, name="Olivia's court of every vampire I have ever opened")
    page.set_viewport_size({"width": 390, "height": 813})
    page.goto(f"https://deck.test/deck-builder/{deck}")
    title = page.locator(".cmdhead h1")
    assert title.evaluate("h => h.clientHeight < 1.5 * parseFloat(getComputedStyle(h).lineHeight)")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_card_the_deck_only_plans_is_still_a_second_copy(builder):
    db, page = builder
    deck = _new_deck(db)
    _plan(db, deck, "1 Sol Ring (TST) ring")
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator("#q").fill("Sol Ring")
    page.get_by_role("button", name="Add Sol Ring").click()
    page.locator("#refuse").filter(has_text="Sol Ring is in the deck already.").wait_for()
    assert _line(db, deck, "Sol Ring")["held"] == 0


def test_a_shortfall_free_copies_only_partly_fill_still_says_what_to_buy(builder):
    db, page = builder
    conn = sqlite3.connect(db)
    for _ in range(3):
        _own(conn, "plains")
    conn.commit()
    conn.close()
    deck = _new_deck(db)
    _plan(db, deck, "5 Plains (TST) plains")
    line = _line(db, deck, "Plains")
    assert (line["status"], len(line["free_ids"]), line["to_buy"]) == ("free", 3, 2)
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator("#phead").filter(has_text="2 to buy").wait_for()
    page.locator("#basics").filter(has_text="3 free, 2 to buy").wait_for()


def test_basic_counts_take_free_copies_and_release_them_again(tmp_path):
    db = str(tmp_path / "walk.sqlite")
    _build_walk(db)
    conn = sqlite3.connect(db)
    for _ in range(3):
        _own(conn, "plains")
    conn.commit()
    conn.close()
    deck = _new_deck(db)

    def counts():
        line = _line(db, deck, "Plains")
        return line["quantity"], line["held"], line["planned"]

    assert _call(db, "PUT", f"/api/deck-builder/{deck}/basics", {"Plains": 3})[0] == 200
    assert counts() == (3, 3, 3)
    assert _call(db, "PUT", f"/api/deck-builder/{deck}/basics", {"Plains": 1})[0] == 200
    assert counts() == (1, 1, 1)
    status, out = _call(db, "PUT", f"/api/deck-builder/{deck}/basics", {"Plains": 100})
    assert (status, out["refusal"]["kind"]) == (409, "deck_full")
    assert counts() == (1, 1, 1)

    # A constructed deck with no plan gets copies, not a plan.
    built = _new_deck(db, state="constructed")
    assert _call(db, "PUT", f"/api/deck-builder/{built}/basics", {"Plains": 2})[0] == 200
    line = _line(db, built, "Plains")
    assert (line["held"], line["planned"]) == (2, 0)


def test_a_copy_in_a_binder_a_cube_or_the_mail_says_where_it_is(builder):
    db, page = builder
    _sql(db, "INSERT INTO binders (id, name, created_at, updated_at) VALUES (1, 'Trades', ?, ?)", NOW, NOW)
    _sql(db, "UPDATE collection SET binder_id = 1 WHERE printing_id = 'ring'")
    _sql(db, "INSERT INTO cubes (id, name, created_at, updated_at) VALUES (1, 'Vintage', ?, ?)", NOW, NOW)
    _sql(db, "INSERT INTO cube_copies (cube_id, collection_id)"
             " SELECT 1, id FROM collection WHERE printing_id = 'stone'")
    _sql(db, "UPDATE collection SET status = 'ordered' WHERE printing_id = 'ponder'")
    deck = _new_deck(db)
    _plan(db, deck, "1 Sol Ring (TST) ring", "1 Mind Stone (TST) stone", "1 Ponder (TST) ponder")
    page.goto(f"https://deck.test/deck-builder/{deck}")

    def row(name):
        return page.locator(f'#table .trow:has(.face:text-is("{name}"))')

    row("Sol Ring").filter(has_text="In Trades").wait_for()
    row("Ponder").filter(has_text="On order").wait_for()
    row("Mind Stone").filter(has_text="In cube Vintage").wait_for()
    assert row("Mind Stone").get_by_role("button", name="Take it").count() == 0
    row("Sol Ring").get_by_role("button", name="Take it").click()
    page.locator(".toast").filter(has_text="that binder is now short one").wait_for()
    row("Sol Ring").filter(has_text="Assigned").wait_for()


@pytest.mark.parametrize("start, then", [
    ("collection", "Assigned"), ("list", "Import an expected list")])
def test_each_other_way_to_start_a_deck(builder, start, then):
    _, page = builder
    page.goto("https://deck.test/deck-builder")
    page.locator("#cq").fill("arbiter")
    page.locator("#cfrom").select_option(start)
    page.get_by_role("button", name="Create with Grand Arbiter").click()
    page.locator("#table .trow, .sheet").filter(has_text=then).first.wait_for()


def test_each_kind_of_search_term_narrows_the_lines(builder):
    db, page = builder
    deck = _new_deck(db)
    _sql(db, "INSERT INTO deck_cards (deck_id, printing_id, collection_id, zone)"
             " SELECT ?, printing_id, id, 'mainboard' FROM collection WHERE printing_id = 'ring'", deck)
    _plan(db, deck, "1 Sol Ring (TST) ring", "1 Counterspell (TST) counter",
          "1 Swords to Plowshares (TST) swords", "1 Rhystic Study (TST) study")
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator("#table .trow").nth(3).wait_for()
    for term, expected in [
            ("is:assigned", ["Sol Ring"]), ("is:free", ["Counterspell"]),
            ("is:away", ["Swords to Plowshares"]), ("is:buy", ["Rhystic Study"]),
            ("t:instant", ["Counterspell", "Swords to Plowshares"]), ("mv:3", ["Rhystic Study"]),
            ("mv<2", ["Sol Ring", "Swords to Plowshares"]), ("ring", ["Sol Ring"]),
            ("t:instant is:free", ["Counterspell"])]:
        page.locator("#q").fill(term)
        assert sorted(page.locator("#table .trow .nm").all_inner_texts()) == expected, term


def test_the_deck_is_saved_bought_for_and_deleted(builder):
    db, page = builder
    deck = _new_deck(db)
    _plan(db, deck, "1 Counterspell (TST) counter", "1 Rhystic Study (TST) study")
    page.goto(f"https://deck.test/deck-builder/{deck}")

    def menu(item):
        page.get_by_role("button", name="More", exact=True).click()
        page.get_by_role("menuitem", name=item).click()

    page.locator("#phead").get_by_role("button", name="Buy 1").click()
    with page.expect_response(lambda r: r.url.endswith("/api/wishlist/bulk")):
        page.get_by_role("menuitem", name="Add them to the wishlist").click()
    assert _sql(db, "SELECT oracle_id FROM wishlist") == [("o-study",)]

    menu("Basic lands…")
    page.get_by_role("button", name="Recommended").click()
    page.wait_for_function("+document.querySelector('[data-basic=\"Island\"]').value > 0")
    page.get_by_role("button", name="Cancel").click()

    menu("Deck details…")
    page.locator("#f-name").fill("Renamed")
    page.locator("#f-state").select_option("ready")
    page.get_by_role("button", name="Save").click()
    page.locator("#phead h1").filter(has_text="Renamed").wait_for()
    assert _call(db, "GET", f"/api/decks/{deck}")[1]["state"] == "ready"

    menu("Delete deck…")
    page.get_by_role("button", name="Delete", exact=True).click()
    page.wait_for_url("https://deck.test/decks")
    assert _sql(db, "SELECT COUNT(*) FROM decks WHERE id = ?", deck) == [(0,)]


def test_deleting_a_copy_from_its_sheet_asks_first(builder):
    db, page = builder
    deck = _new_deck(db)
    _plan(db, deck, "1 Counterspell (TST) counter")
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator("#table .trow .nm").click()

    def copies():
        return _sql(db, "SELECT COUNT(*) FROM collection WHERE printing_id = 'counter'")[0][0]

    def ask():
        page.locator(".copyrow").click()
        page.locator('[data-act="copymore"]').click()
        page.get_by_role("menuitem", name="Delete copy…").click()
        page.get_by_text("This cannot be undone.").wait_for()

    ask()
    page.get_by_role("button", name="Cancel").click()
    assert copies() == 1
    page.locator('[data-act="cs-back"]').click()
    ask()
    with page.expect_response(lambda r: r.request.method == "DELETE"):
        page.get_by_role("button", name="Delete", exact=True).click()
    assert copies() == 0


def test_saving_the_basics_unchanged_keeps_each_planned_printing_and_copy(builder):
    db, _ = builder
    _sql(db, "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity,"
             " finishes, card_name) VALUES ('plains2', 'o-plains', 'tst', 'plains2', 'common',"
             " '[\"nonfoil\"]', 'Plains')")
    deck = _new_deck(db)
    _plan(db, deck, "2 Plains (TST) plains", "3 Plains (TST) plains2")

    def planned():
        return _sql(db, "SELECT printing_id, quantity FROM deck_expected_cards WHERE deck_id = ?"
                        " ORDER BY printing_id", deck)

    def save(n):
        assert _call(db, "PUT", f"/api/deck-builder/{deck}/basics", {"Plains": n})[0] == 200

    save(5)
    assert planned() == [("plains", 2), ("plains2", 3)]
    save(6)
    assert sorted(q for _, q in planned()) == [3, 3]
    save(2)
    assert sum(q for _, q in planned()) == 2 and len(planned()) == 1


def test_a_snow_basic_is_counted_in_the_basics_line(builder):
    db, page = builder
    _sql(db, "INSERT INTO cards (oracle_id, name, type_line, color_identity) VALUES"
             " ('o-snow', 'Snow-Covered Plains', 'Basic Snow Land — Plains', '[\"W\"]')")
    _sql(db, "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity,"
             " finishes, card_name) VALUES ('snow', 'o-snow', 'tst', 'snow', 'common',"
             " '[\"nonfoil\"]', 'Snow-Covered Plains')")
    deck = _new_deck(db)
    _plan(db, deck, "4 Snow-Covered Plains (TST) snow")
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator("#basics").filter(has_text="4 Snow-Covered Plains").wait_for()
    assert page.locator("#table .trow").count() == 0
    page.get_by_role("button", name="Change…").click()
    page.locator('[data-basic="Snow-Covered Plains"]').fill("2")
    page.get_by_role("button", name="Save").click()
    page.locator("#basics").filter(has_text="2 Snow-Covered Plains").wait_for()


def test_the_curve_counts_cards_by_type_not_by_the_category_they_are_filed_in(builder):
    db, page = builder
    deck = _new_deck(db)
    _plan(db, deck, "1 Sol Ring (TST) ring", "1 Counterspell (TST) counter")
    assert _call(db, "PUT", f"/api/deck-builder/{deck}/category",
                 {"oracle_id": "o-ring", "category": "Lands"})[0] == 200
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator(".side").filter(has_text="2 spells").wait_for()


def test_a_search_for_cards_to_add_takes_percent_as_a_letter(builder):
    db, _ = builder
    deck = _new_deck(db)
    assert _call(db, "GET", f"/api/deck-builder/{deck}/owned?q=S%25g")[1] == []


def test_lines_group_and_sort_as_chosen_and_the_view_is_remembered(builder):
    db, page = builder
    deck = _new_deck(db)
    _plan(db, deck, "1 Sol Ring (TST) ring", "1 Counterspell (TST) counter",
          "1 Swords to Plowshares (TST) swords")
    page.goto(f"https://deck.test/deck-builder/{deck}")

    def choose(item):
        page.get_by_role("button", name="Group and sort").click()
        page.get_by_role("menuitemcheckbox", name=item).or_(
            page.get_by_role("menuitemradio", name=item)).or_(
            page.get_by_role("menuitem", name=item)).click()

    def names():
        return page.locator("#table .trow .nm").all_inner_texts()

    page.locator("#table .trow").nth(2).wait_for()
    choose("Group by type")
    page.locator("#g-instant").wait_for()
    choose("Group by copy")
    page.locator("#g-free").wait_for()
    choose("Group by category")
    choose("Sort by name")
    page.locator('.tmpl[data-cat="lands"]').wait_for()
    by_name = names()
    page.locator('#table [data-sort="name"]').click()
    assert names() != by_name
    page.get_by_role("button", name="Compact").click()
    page.reload()
    page.locator("#table .trow").nth(2).wait_for()
    assert page.get_by_role("button", name="Compact").get_attribute("aria-pressed") == "true"


def test_adding_the_expected_cards_again_warns_and_the_list_can_be_copied(builder):
    db, page = builder
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    deck = _new_deck(db)
    _plan(db, deck, "1 Counterspell (TST) counter")
    page.goto(f"https://deck.test/deck-builder/{deck}")

    def menu(item):
        page.get_by_role("button", name="More", exact=True).click()
        page.get_by_role("menuitem", name=item).click()

    def copies():
        return _sql(db, "SELECT COUNT(*) FROM collection WHERE printing_id = 'counter'")[0][0]

    menu("Copy the list")
    page.locator(".toast").filter(has_text="Copied the list").wait_for()
    assert page.evaluate("navigator.clipboard.readText()").split("\n") == [
        "1 Grand Arbiter (TST) arbiter", "1 Counterspell (TST) counter"]

    menu("Add the expected cards to the collection…")
    page.locator(".toast").filter(has_text="to your collection").wait_for()
    assert copies() == 2
    menu("Add the expected cards to the collection…")
    page.get_by_text("You already added this deck's cards").wait_for()
    page.get_by_role("button", name="Cancel").click()
    assert copies() == 2
    menu("Add the expected cards to the collection…")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/acquire")):
        page.get_by_role("button", name="Add anyway").click()
    assert copies() == 3


@pytest.mark.parametrize("status, action, becomes", [
    ("ordered", "Mark received", "owned"), ("owned", "Lost", "lost")])
def test_a_copys_status_is_changed_from_its_sheet(builder, status, action, becomes):
    db, page = builder
    _sql(db, "UPDATE collection SET status = ? WHERE printing_id = 'counter'", status)
    deck = _new_deck(db)
    _plan(db, deck, "1 Counterspell (TST) counter")
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator("#table .trow .nm").click()
    page.locator(".copyrow").click()
    button = page.get_by_role("button", name=action)
    if not button.count():
        page.locator('[data-act="status"]').click()
        button = page.get_by_role("menuitem", name=action)
    with page.expect_response(lambda r: r.request.method == "POST"):
        button.click()
    assert _sql(db, "SELECT status FROM collection WHERE printing_id = 'counter'") == [(becomes,)]


def test_a_refused_change_from_a_copys_sheet_is_said_where_it_can_be_read(builder):
    db, page = builder
    deck = _new_deck(db)
    _plan(db, deck, "1 Counterspell (TST) counter")
    copy_id = _line(db, deck, "Counterspell")["free_ids"][0]
    assert _call(db, "POST", f"/api/deck-builder/{deck}/cards", {"collection_id": copy_id})[0] < 300
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator("#table .trow .nm").click()
    page.locator(".copyrow").click()
    page.locator('[data-act="status"]').click()
    page.get_by_role("menuitem", name="Lost").click()
    page.locator("#refuse [role=alert]").wait_for()
    page.locator("#refuse button").click(timeout=2000)  # nothing lies over the sentence
    assert _sql(db, "SELECT status FROM collection WHERE id = ?", copy_id) == [("owned",)]


@pytest.mark.parametrize("state, said", [
    ("idea", "Built from your collection: 2 cards matched. 1 missing: Rhystic Study (1 short)"),
    ("constructed", "Assigned 1 free copy. 1 card is still to buy")])
def test_assigning_the_free_copies_says_what_is_still_missing(builder, state, said):
    db, page = builder
    deck = _new_deck(db, state=state)
    _plan(db, deck, "1 Counterspell (TST) counter", "1 Rhystic Study (TST) study")
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator("#phead").get_by_role("button", name="Assign 1 free copy").click()
    page.get_by_text(said).wait_for()
    assert _line(db, deck, "Counterspell")["status"] == "in"


def test_a_phones_menu_assigns_and_buys_at_each_shop(builder):
    db, page = builder
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.add_init_script("window.opened = []; window.open = url => window.opened.push(url)")
    page.set_viewport_size({"width": 390, "height": 844})
    deck = _new_deck(db)
    _plan(db, deck, "1 Counterspell (TST) counter", "1 Rhystic Study (TST) study")
    page.goto(f"https://deck.test/deck-builder/{deck}")

    def menu(*items):
        page.get_by_role("button", name="More", exact=True).click()
        for item in items:
            page.locator(".sheet, .menu-list").get_by_text(item, exact=True).click()

    menu("Buy the 1 missing…", "TCGplayer")
    page.wait_for_function("window.opened.length === 1")
    assert page.evaluate("window.opened[0]") == (
        "https://www.tcgplayer.com/massentry?productline=Magic&c=1%20Rhystic%20Study%20%5BTST%5D")
    menu("Buy the 1 missing…", "Card Kingdom")
    page.wait_for_function("window.opened.length === 2")
    assert page.evaluate("window.opened[1]") == "https://www.cardkingdom.com/builder"
    assert page.evaluate("navigator.clipboard.readText()") == "1 Rhystic Study"
    menu("Assign 1 free copy")
    page.get_by_text("1 missing: Rhystic Study").wait_for()
    assert _line(db, deck, "Counterspell")["status"] == "in"


# ── /decks/:id on the design system (sp-em3n9v) ──
# The page file comes from the route table; every /api request is answered by the real
# handler, dispatched as the server dispatches it.

DESKTOP = {"width": 1440, "height": 813}
PHONE = {"width": 390, "height": 844}


def _request(db_path, method, target, body=b""):
    """(status, body) of one request, run through the real handler's own dispatch."""
    def get_conn():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    raw = (f"{method} {target} HTTP/1.1\r\nHost: deck.test\r\nContent-Type: application/json\r\n"
           f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body
    with bind(SingleTenantResolver().resolve(None)):
        handler = bare_handler()
        handler._get_conn = get_conn
        handler.rfile, handler.wfile = io.BytesIO(raw), io.BytesIO()
        handler.client_address, handler.server = ("127.0.0.1", 0), None
        handler.handle_one_request()
    head, _, payload = handler.wfile.getvalue().partition(b"\r\n\r\n")
    return int(head.split()[1]), payload


class World:
    """A database built here, and what the handler says about it."""

    def __init__(self, path):
        self.path = path
        conn = sqlite3.connect(path)
        init_db(conn)
        conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
        conn.commit()
        conn.close()
        self.number = 0

    def run(self, sql, *args):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql, args).fetchall()
        conn.commit()
        conn.close()
        return [tuple(r) for r in rows]

    def repo(self, fn):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        out = fn(DeckRepository(conn))
        conn.commit()
        conn.close()
        return out

    def card(self, pid, name=None, type_line="Creature — Goblin", finishes=("nonfoil",),
             oracle=None, border="black", legality="legal", cmc=1):
        self.number += 1
        oracle = oracle or f"o-{pid}"
        legal = json.dumps({"commander": legality, "standard": legality})
        self.run(
            "INSERT OR IGNORE INTO cards (oracle_id, name, mana_cost, cmc, type_line, colors, color_identity, legalities) "
            "VALUES (?, ?, '{R}', ?, ?, '[\"R\"]', '[\"R\"]', ?)", oracle, name or pid, cmc, type_line, legal)
        self.run(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes, border_color) "
            "VALUES (?, ?, 'tst', ?, 'common', ?, ?)", pid, oracle, str(self.number), json.dumps(list(finishes)), border)
        return pid

    def deck(self, state="idea", fmt="commander", name="Burn", group=None):
        if group:
            self.run("INSERT INTO deck_groups (name, created_at, updated_at) VALUES (?, ?, ?)", group, NOW, NOW)
        self.run("INSERT INTO decks (id, name, format, state_id, deck_group, created_at, updated_at) "
                 "VALUES (1, ?, ?, ?, ?, ?, ?)",
                 name, fmt, {**_STATES, "ready": DECK_STATE_READY}[state], group, NOW, NOW)

    def own(self, pid, zone=None, finish="nonfoil", n=1):
        ids = []
        for _ in range(n):
            ids.append(self.repo(lambda repo: _own(repo.conn, pid)))
            if finish != "nonfoil":
                self.run("UPDATE collection SET finish = ? WHERE id = ?", finish, ids[-1])
        if zone:
            self.repo(lambda repo: repo.add_cards(1, ids, zone=zone))
        return ids

    def plan(self, *lines):
        cards = [{"printing_id": p, "quantity": q, "zone": z, "finish": rest[0] if rest else "nonfoil"}
                 for p, q, z, *rest in lines]
        self.repo(lambda repo: repo.set_expected_cards(1, cards))

    def get(self, path):
        status, body = _request(self.path, "GET", path)
        assert status == 200, (path, status, body)
        return json.loads(body)

    def expected(self):
        return sorted((e["printing_id"], e["zone"], e["quantity"], e["finish"])
                      for e in self.get("/api/decks/1/expected"))

    def held(self):
        return sorted(self.run("SELECT collection_id, zone FROM deck_cards WHERE collection_id IS NOT NULL"))


@pytest.fixture
def world(tmp_path):
    return World(str(tmp_path / "design.sqlite"))


@pytest.fixture
def visit(browser, world):
    contexts, errors = [], []

    def visit_(viewport=DESKTOP, query="", deck=1, ready="#tabs button"):
        def fulfill(route):
            request = route.request
            url = urlparse(request.url)
            if url.netloc != "deck.test":
                route.abort()
                return
            if url.path.startswith("/api/"):
                target = url.path + (f"?{url.query}" if url.query else "")
                status, body = _request(world.path, request.method, target, request.post_data_buffer or b"")
                route.fulfill(status=status, content_type="application/json", body=body)
                return
            if url.path == "/decks":  # where Delete leads; that page is not under test
                route.fulfill(status=200, content_type="text/html", body="")
                return
            page_route = match_page_route(url.path)
            file = (STATIC / page_route.template if page_route
                    else STATIC / url.path.removeprefix("/static/"))
            if not file.is_file():
                route.fulfill(status=404, body="")
                return
            route.fulfill(status=200, body=file.read_bytes(),
                          content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"))

        ctx = browser.new_context(viewport=viewport)
        contexts.append(ctx)
        page = ctx.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", fulfill)
        page.add_init_script(
            "window.copied = []; Object.defineProperty(navigator, 'clipboard', "
            "{value: {writeText: async t => { window.copied.push(t); }}});")
        page.goto(f"https://deck.test/decks/{deck}{query}")
        page.wait_for_selector(ready)
        return page

    yield visit_
    for ctx in contexts:
        ctx.close()
    assert not errors, errors


def _lines(page):
    """[(group, name, qty, standing badges)] as the List view draws them."""
    return [tuple(line) for line in page.locator("#cards .ctable").evaluate(
        """table => {
            let group = '';
            const out = [];
            for (const node of table.children) {
                if (node.classList.contains('tgroup')) group = node.querySelector('h2').childNodes[0].textContent;
                if (!node.classList.contains('trow')) continue;
                out.push([group, node.querySelector('.nm').textContent,
                    node.querySelector('.c-qty, .c-step').textContent.replace(/[−+]/g, '').trim(),
                    [...node.querySelectorAll('.c-standing .badge')].map(b => b.textContent).join(', ')]);
            }
            return out;
        }""")]


def _search(page, term):
    page.locator("#q").fill(term)
    return sorted({name for _, name, _, _ in _lines(page)}) if page.locator("#cards .ctable").count() else []


def _toast(page, text):
    page.locator(".toast", has_text=text).wait_for()


def _menu(page, button, item):
    page.locator(button).click()
    page.locator(".menu-list [role^=menuitem]", has_text=item).click()


def _open_line(page, name, group):
    index = [(g, n) for g, n, _, _ in _lines(page)].index((group, name))
    page.locator("#cards .trow .c-name").nth(index).click()
    page.locator(".sheet .cardsheet").wait_for()


def _move(page, name, group, to):
    _open_line(page, name, group)
    page.locator('.sheet [data-act="deck-zone"]').click()
    page.locator(".popover [role=menuitem]", has_text=to).click()


@pytest.mark.parametrize("fmt, size", [("commander", 100), ("standard", 60)])
def test_the_header_names_the_deck_its_size_value_state_and_group(world, visit, fmt, size):
    world.card("bears", "Grizzly Bears")
    world.deck("constructed", fmt=fmt, group="Cube packs")
    world.own("bears", "mainboard", n=2)
    world.run("INSERT INTO latest_prices (set_code, collector_number, source, price_type, price, observed_at) "
              "VALUES ('tst', '1', 'tcgplayer', 'normal', 2.5, ?)", NOW)
    page = visit()
    assert page.locator("h1").inner_text() == "Burn"
    facts = page.locator("#facts").inner_text()
    for part in [f"2 of {size} cards", "$5.00", "Constructed", "Cube packs"]:
        assert part in " ".join(facts.split()), facts
    assert page.locator("#facts a#group").get_attribute("href") == "/deck-groups/1"


def _record(world, pid):
    world.run("UPDATE decks SET commander_printing_id = ?, commander_oracle_id = ?", pid, f"o-{pid}")


@pytest.mark.parametrize("case", ["zone-only", "recorded-in-mainboard", "recorded-no-line", "two-in-zone", "none"])
def test_the_commander_is_shown_from_the_zone_or_the_record(world, visit, case):
    for pid, name in [("aaa", "Aaa Chief"), ("zzz", "Zzz Chief"), ("bears", "Grizzly Bears")]:
        world.card(pid, name, "Legendary Creature — Goblin" if pid != "bears" else "Creature — Bear")
    world.deck()
    lines = [("bears", 1, "mainboard")]
    if case == "zone-only":
        lines.append(("zzz", 1, "commander"))
    if case == "recorded-in-mainboard":
        lines.append(("zzz", 1, "mainboard"))
    if case == "two-in-zone":
        lines += [("aaa", 1, "commander"), ("zzz", 1, "commander")]
    if case in ("recorded-in-mainboard", "recorded-no-line", "two-in-zone"):
        world.card("other", "Other")
        _record(world, "zzz")
    world.plan(*lines)
    page = visit()
    header = page.locator("#commander").inner_text()
    if case == "none":
        assert "No commander set" in header and page.locator("#setcmd").count() == 1
        return
    assert "Zzz Chief" in header and "No commander set" not in header
    assert page.locator("#setcmd").count() == 0
    drawn = _lines(page)
    assert drawn[0][0] == "Commander"
    assert [g for g, n, _, _ in drawn if n == "Zzz Chief"] == ["Commander"]


@pytest.mark.parametrize("through", ["menu", "sheet"])
def test_set_commander_moves_the_line_and_records_both_ids(world, visit, through):
    world.card("aaa", "Aaa Chief", "Legendary Creature — Goblin")
    world.card("zzz", "Zzz Chief", "Legendary Creature — Goblin")
    world.card("sword", "Sword", "Legendary Artifact — Equipment")
    world.card("bears", "Grizzly Bears")
    world.deck()
    world.plan(*[(p, 1, "mainboard") for p in ("aaa", "zzz", "sword", "bears")])
    page = visit()
    if through == "menu":
        page.locator("#setcmd").click()
        assert page.locator(".popover [role=menuitem]").all_inner_texts() == ["Aaa Chief", "Zzz Chief"]
        page.locator(".popover [role=menuitem]", has_text="Zzz Chief").click()
    else:
        _open_line(page, "Zzz Chief", "Creatures")
        page.locator('.sheet [data-act="deck-mkcmd"]').click()
    _toast(page, "Zzz Chief is the commander")
    assert "Zzz Chief" in page.locator("#commander").inner_text()
    assert _lines(page)[0][:2] == ("Commander", "Zzz Chief")
    deck = world.get("/api/decks/1")
    assert (deck["commander_printing_id"], deck["commander_oracle_id"]) == ("zzz", "o-zzz")


def test_moving_a_planned_line_of_an_idea_deck_keeps_its_quantity_and_finish(world, visit):
    world.card("bolt", "Bolt", "Instant", finishes=("nonfoil", "foil"))
    world.card("bears", "Bears")
    world.deck(fmt="standard")
    world.plan(("bolt", 2, "mainboard", "foil"), ("bears", 1, "mainboard"))
    page = visit()
    _move(page, "Bolt", "Instants", "Sideboard")
    _toast(page, "Bolt moved to the sideboard")
    assert ("Sideboard", "Bolt", "2", "2 to buy") in _lines(page)
    assert world.expected() == [("bears", "mainboard", 1, "nonfoil"), ("bolt", "sideboard", 2, "foil")]


def test_moving_onto_a_zone_that_plans_the_printing_makes_one_line(world, visit):
    world.card("bolt", "Bolt", "Instant")
    world.deck(fmt="standard")
    world.plan(("bolt", 3, "mainboard"), ("bolt", 1, "sideboard"))
    page = visit()
    _move(page, "Bolt", "Instants", "Sideboard")
    _toast(page, "Bolt moved to the sideboard")
    assert [line[:3] for line in _lines(page)] == [("Sideboard", "Bolt", "4")]


def test_moving_a_line_of_a_constructed_deck_with_no_list_moves_its_copies(world, visit):
    world.card("bears", "Bears")
    world.deck("constructed", fmt="standard")
    ids = world.own("bears", "mainboard", n=2)
    page = visit()
    _move(page, "Bears", "Creatures", "Sideboard")
    _toast(page, "Bears moved to the sideboard")
    assert _lines(page) == [("Sideboard", "Bears", "2", "")]
    assert world.held() == [(i, "sideboard") for i in ids]


@pytest.mark.parametrize("held", ["bolt", "bolt2"])
def test_moving_a_held_planned_line_takes_the_plan_with_it(world, visit, held):
    world.card("bolt", "Bolt", "Instant")
    world.card("bolt2", "Bolt", "Instant", oracle="o-bolt")
    world.deck("constructed", fmt="standard")
    world.own(held, "mainboard")
    world.plan(("bolt", 1, "mainboard"))
    page = visit()
    before = _lines(page)
    _move(page, "Bolt", "Instants", "Sideboard")
    _toast(page, "Bolt moved to the sideboard")
    assert _lines(page) == [("Sideboard", "Bolt", "1", before[0][3])]
    assert world.expected() == [("bolt", "sideboard", 1, "nonfoil")]


def test_moving_one_printing_of_a_planned_basic_leaves_the_other(world, visit):
    world.card("a", "Swamp", "Basic Land — Swamp")
    world.card("b", "Swamp", "Basic Land — Swamp", oracle="o-a")
    world.deck("constructed", fmt="standard")
    world.own("a", "mainboard", n=4)
    world.own("b", "mainboard", n=4)
    world.plan(("a", 8, "mainboard"))
    world.run("UPDATE printings SET image_uri = 'https://img.test/normal/' || printing_id || '.jpg'")
    page = visit()
    page.locator(".trow.basics .nm").hover()
    expect(page.locator(".peek")).to_have_count(0)
    page.locator(".trow.basics").click()
    page.locator("#cards .trow:not(.basics) .nm").first.hover()
    expect(page.locator(".peek")).to_have_count(1)
    index = [(n, q) for _, n, q, _ in _lines(page)].index(("Swamp", "4"))
    second = [i for i, line in enumerate(_lines(page)) if line[1] == "Swamp"][1]
    assert index < second
    page.locator("#cards .trow .c-name").nth(second).click()
    page.locator('.sheet [data-act="deck-zone"]').click()
    page.locator(".popover [role=menuitem]", has_text="Sideboard").click()
    _toast(page, "Swamp moved to the sideboard")
    assert _lines(page) == [("Lands", "Swamp", "4", ""), ("Sideboard", "Swamp", "4", "")]


def test_moving_an_off_list_line_leaves_the_plan_alone(world, visit):
    world.card("a", "Bolt", "Instant")
    world.card("b", "Bolt", "Instant", oracle="o-a")
    world.deck("constructed", fmt="standard")
    world.own("a", "mainboard", n=8)
    world.own("b", "mainboard")
    world.plan(("a", 8, "mainboard"))
    plan = world.expected()
    page = visit()
    off = [i for i, line in enumerate(_lines(page)) if line[3] == "not on list"][0]
    page.locator("#cards .trow .c-name").nth(off).click()
    page.locator('.sheet [data-act="deck-zone"]').click()
    page.locator(".popover [role=menuitem]", has_text="Sideboard").click()
    _toast(page, "Bolt moved to the sideboard")
    assert _lines(page) == [("Instants", "Bolt", "8", ""), ("Sideboard", "Bolt", "1", "not on list")]
    assert world.expected() == plan


def test_a_refused_move_shows_the_servers_message_and_changes_nothing(world, visit):
    world.card("bolt", "Bolt", "Instant", finishes=("nonfoil", "foil"))
    world.deck(fmt="standard")
    world.plan(("bolt", 1, "mainboard"), ("bolt", 1, "sideboard", "foil"))
    page = visit()
    before, plan = _lines(page), world.expected()
    _move(page, "Bolt", "Instants", "Sideboard")
    _toast(page, "a zone plans one finish of a printing")
    assert (_lines(page), world.expected()) == (before, plan)


def test_moving_to_the_commander_zone_shows_the_card_and_records_it(world, visit):
    world.card("aaa", "Aaa Chief", "Legendary Creature — Goblin")
    world.deck()
    world.plan(("aaa", 1, "mainboard"))
    page = visit()
    _move(page, "Aaa Chief", "Creatures", "Commander")
    _toast(page, "Aaa Chief moved to the commander")
    assert "Aaa Chief" in page.locator("#commander").inner_text()
    deck = world.get("/api/decks/1")
    assert (deck["commander_oracle_id"], deck["commander_printing_id"]) == ("o-aaa", "aaa")


def test_a_deck_that_cannot_be_read_says_so_in_the_cards_area_with_a_way_back(world, visit):
    status, body = _request(world.path, "GET", "/api/decks/999")
    assert status == 404
    message = json.loads(body)["error"]
    page = visit(deck=999, ready="#cards")
    state = page.locator("#cards .empty")
    expect(state).to_contain_text(f"Deck not loaded: {message}")
    assert state.get_by_role("link", name="All decks").get_attribute("href") == "/decks"
    assert message not in page.locator("#title").inner_text()
    # nothing is offered that would act on, or draw over, a deck that was never read
    for gone in ("#addbtn", "#edit", "#more", "#q", "#tabs"):
        expect(page.locator(gone)).to_be_hidden()
    page.set_viewport_size(PHONE)
    expect(state).to_be_visible()


@pytest.mark.parametrize("finish", ["foil", "etched"])
def test_a_foil_or_etched_tag_wears_a_translucent_wash(world, visit, finish):
    world.card("bolt", "Bolt", "Instant", finishes=(finish,))
    world.deck("constructed")
    world.own("bolt", "mainboard", finish=finish)
    page = visit()
    image = page.locator(".trow .tag.foil").evaluate("n => getComputedStyle(n).backgroundImage")
    assert "gradient" in image
    stops = re.findall(r"rgba?\(([^)]*)\)", image)
    assert stops and all(len(s.split(",")) == 4 and float(s.split(",")[3]) < 1 for s in stops), image


def test_the_lines_group_by_zone_and_type_and_search_is_the_only_filter(world, visit):
    for pid, name, kind in [("buy", "Buy", "Instant"), ("ord", "Ordered", "Instant"), ("short", "Short", "Sorcery"),
                            ("off", "Off", "Creature — Ape"), ("cmd", "Chief", "Legendary Creature — Ape"),
                            ("side", "Side", "Artifact")]:
        world.card(pid, name, kind)
    world.deck("constructed")
    world.own("off", "mainboard")
    world.own("cmd", "commander")
    world.own("side", "sideboard")
    world.own("short")
    [ordered] = world.own("ord")
    world.run("UPDATE collection SET status = 'ordered' WHERE id = ?", ordered)
    world.plan(("buy", 1, "mainboard"), ("ord", 1, "mainboard"), ("short", 1, "mainboard"),
               ("cmd", 1, "commander"), ("side", 1, "sideboard"))
    page = visit()
    drawn = _lines(page)
    assert (drawn[0][:2], drawn[-1][:2]) == (("Commander", "Chief"), ("Sideboard", "Side"))
    badges = {name: standing for _, name, _, standing in drawn}
    assert (badges["Buy"], badges["Ordered"], badges["Short"], badges["Off"]) == (
        "1 to buy", "1 on order", "1 short", "not on list")
    groups = page.locator("#cards .tgroup h2").all_inner_texts()
    assert any("Commander" in g and "1" in g for g in groups) and any("Sideboard" in g and "1" in g for g in groups)
    assert [_search(page, t) for t in ("is:tobuy", "is:ordered", "is:short", "is:offlist")] == [
        ["Buy"], ["Ordered"], ["Short"], ["Off"]]
    assert _search(page, "t:creature") == ["Chief", "Off"]
    assert page.locator("select").count() == 0


def _peeks_at_the_line_under_the_pointer(page, rows):
    """A pointer over a line of 'Card NN' (printing cNN) sees that card, and only while it is there."""
    def peeked(row):
        name = row.locator(".nm").inner_text()
        image = page.locator(".peek .frame img")
        expect(image).to_have_count(1)
        expect(image).to_have_attribute("src", f"https://img.test/normal/c{int(name.split()[1])}.jpg")
        return name

    line = page.locator(rows)
    line.nth(0).locator(".nm").hover()
    peeked(line.nth(0))
    line.nth(1).locator(".nm").hover()
    peeked(line.nth(1))
    page.mouse.move(1, 1)
    expect(page.locator(".peek")).to_have_count(0)

    line.nth(0).locator(".nm").hover()
    was = peeked(line.nth(0))
    page.locator("#q").fill('"Card 1"')  # the pointer stays; Card 10 takes the first line
    expect(line).to_have_count(2)
    assert peeked(line.nth(0)) != was
    page.locator("#q").fill("")
    expect(line).to_have_count(12)

    line.nth(0).locator(".nm").hover()
    peeked(line.nth(0))
    line.nth(0).locator(".nm").click()
    page.locator(".sheet .cardsheet").wait_for()
    expect(page.locator(".peek")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(page.locator(".sheet")).to_have_count(0)


def _peeks_at_the_line_scrolled_under_the_pointer(page):
    size = page.viewport_size
    page.set_viewport_size({"width": size["width"], "height": 500})
    first = page.locator("#cards .trow .nm").first
    first.hover()
    image = page.locator(".peek .frame img")
    expect(image).to_have_attribute("src", "https://img.test/normal/c0.jpg")
    box = first.bounding_box()
    page.mouse.wheel(0, box["height"] * 4)
    expect(image).not_to_have_attribute("src", "https://img.test/normal/c0.jpg")
    under = page.evaluate(
        "([x, y]) => document.elementFromPoint(x, y).closest('.trow').querySelector('.nm').textContent",
        [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
    expect(image).to_have_attribute("src", f"https://img.test/normal/c{int(under.split()[1])}.jpg")
    page.mouse.move(1, 1)
    page.mouse.wheel(0, -10000)
    page.set_viewport_size(size)


def test_the_three_views_draw_the_lines_and_grid_keeps_its_cards_a_row(world, visit):
    for i in range(12):
        world.card(f"c{i}", f"Card {i:02}")
    world.deck()
    world.plan(*[(f"c{i}", 1, "mainboard") for i in range(12)])
    world.run("UPDATE printings SET image_uri = 'https://img.test/normal/' || printing_id || '.jpg'")
    page = visit()
    assert page.locator("#cards .trow").count() == 12
    _peeks_at_the_line_under_the_pointer(page, "#cards .trow")
    _peeks_at_the_line_scrolled_under_the_pointer(page)
    page.locator('#view [data-view="compact"]').click()
    assert page.locator("#cards .crow").count() == 12
    _peeks_at_the_line_under_the_pointer(page, "#cards .crow")
    page.locator('#view [data-view="images"]').click()
    assert page.locator("#cards .tile").count() == 12
    page.locator("#cards .tile").first.hover()
    assert page.locator(".peek").count() == 0

    def per_row():
        tops = page.locator("#cards .tile").evaluate_all("ts => ts.map(t => Math.round(t.getBoundingClientRect().top))")
        return tops.count(tops[0])

    assert per_row() == 6
    page.locator("#gridsize").get_by_role("button", name="Fewer a row").click()
    assert per_row() == 5
    page.reload()
    page.wait_for_selector("#cards .tile")
    assert per_row() == 5


def test_grid_draws_every_basic_land_the_list_folds_into_one_row(world, visit):
    world.card("swamp", "Swamp", "Basic Land — Swamp")
    world.card("forest", "Forest", "Basic Land — Forest")
    world.deck("constructed", fmt="standard")
    world.own("swamp", "mainboard", n=3)
    world.own("forest", "mainboard", n=2)
    page = visit()
    page.locator('#view [data-view="images"]').click()
    tiles = page.locator("#cards .tile")
    assert sorted((t.get_attribute("title"), t.locator(".q").inner_text()) for t in tiles.all()) == [
        ("Forest", "2×"), ("Swamp", "3×")]


def test_the_curves_last_label_finds_every_mana_value_it_counts(world, visit):
    for pid, cmc in [("Six", 6), ("Seven", 7), ("Eight", 8)]:
        world.card(pid, pid, cmc=cmc)
    world.deck()
    world.plan(("Six", 1, "mainboard"), ("Seven", 1, "mainboard"), ("Eight", 1, "mainboard"))
    page = visit(query="?tab=stats")
    for label, found in [("7+", ["Eight", "Seven"]), ("6", ["Six"])]:
        page.locator(".curve-x span", has_text=label).click()
        assert sorted(name for _, name, _, _ in _lines(page)) == found
        page.locator('[data-tab="stats"]').click()


def _sheet_count(page, count, zone="mainboard"):
    page.locator(".sheet .deck-sect .stats", has_text=f"{count} in the {zone}").wait_for()


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE])
def test_stepping_from_the_card_sheet_keeps_it_open_on_the_new_count(world, visit, viewport):
    world.card("bears", "Bears")
    world.deck("constructed")
    world.own("bears", zone="mainboard")
    world.own("bears", n=2)
    page = visit(viewport)
    _open_line(page, "Bears", "Creatures")
    for name, count in [("One more", 2), ("One more", 3), ("One fewer", 2)]:
        page.locator(".sheet .deck-sect .stepper").get_by_role("button", name=name).click()
        _toast(page, f"Bears: {count} in the deck")
        _sheet_count(page, count)
        assert page.locator(".sheet .deck-sect .stepper .num").inner_text() == str(count)
        assert _lines(page) == [("Creatures", "Bears", str(count), "")]
        assert len(world.held()) == count
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_a_step_past_the_plan_counts_the_printing_in_the_sheet_and_toast(world, visit):
    world.card("bears", "Bears")
    world.deck("constructed")
    world.plan(("bears", 1, "mainboard"))
    world.own("bears", zone="mainboard")
    world.own("bears")
    page = visit()
    _open_line(page, "Bears", "Creatures")
    page.locator('.sheet [data-act="deck-inc"]').click()
    _toast(page, "Bears: 2 in the deck")
    _sheet_count(page, 2)


def test_a_refused_step_leaves_the_sheet_open_and_says_why(world, visit):
    world.card("bears", "Bears")
    world.deck("constructed")
    world.own("bears", zone="mainboard")
    page = visit()
    _open_line(page, "Bears", "Creatures")
    world.own("bears", zone="mainboard")  # the store moves on under the open sheet
    page.locator('.sheet [data-act="deck-inc"]').click()
    _toast(page, "No unassigned copy available")
    _sheet_count(page, 2)
    assert [qty for _, _, qty, _ in _lines(page)] == ["2"]


def test_an_idea_decks_sheet_counts_its_plan_not_the_extra_copy_held(world, visit):
    world.card("bears", "Bears")
    world.deck()
    world.plan(("bears", 1, "mainboard"))
    world.own("bears", zone="mainboard", n=2)
    page = visit()
    _open_line(page, "Bears", "Creatures")
    _sheet_count(page, 1)
    page.locator('.sheet [data-act="deck-inc"]').click()
    _toast(page, "Bears: 2 in the deck")
    _sheet_count(page, 2)
    for count in (1, 0):
        page.locator('.sheet [data-act="deck-dec"]').click()
        _toast(page, f"Bears: {count} in the deck")
    page.locator(".sheet").wait_for(state="detached")


def test_stepping_a_recorded_commander_off_its_line_closes_the_sheet(world, visit):
    world.card("krenko", "Krenko", "Legendary Creature — Goblin")
    world.deck()
    world.plan(("krenko", 1, "commander"))
    _record(world, "krenko")
    page = visit()
    _open_line(page, "Krenko", "Commander")
    page.locator('.sheet [data-act="deck-dec"]').click()
    _toast(page, "Krenko: 0 in the deck")
    page.locator(".sheet").wait_for(state="detached")


def test_stepping_the_last_planned_copy_off_closes_the_sheet(world, visit):
    world.card("bears", "Bears")
    world.deck()
    world.plan(("bears", 1, "mainboard"))
    page = visit()
    _open_line(page, "Bears", "Creatures")
    page.locator('.sheet [data-act="deck-dec"]').click()
    _toast(page, "Bears: 0 in the deck")
    page.locator(".sheet").wait_for(state="detached")
    assert world.expected() == []


def test_a_lines_own_stepper_says_the_new_count(world, visit):
    world.card("bears", "Bears")
    world.deck()
    world.plan(("bears", 1, "mainboard"))
    page = visit()
    page.locator("#edit").click()
    page.locator('#view [data-view="list"]').click()
    page.locator(".trow", has_text="Bears").locator('[data-step="1"]').click()
    _toast(page, "Bears: 2 in the deck")
    assert [qty for _, _, qty, _ in _lines(page)] == ["2"]


def test_edit_mode_steps_swaps_and_removes_lines(world, visit):
    world.card("bolt", "Bolt", "Instant")
    world.card("bolt2", "Bolt", "Instant", oracle="o-bolt")
    world.card("bears", "Bears")
    world.deck()
    world.plan(("bolt", 1, "mainboard"), ("bears", 1, "mainboard"))
    page = visit()
    page.locator("#edit").click()
    row = page.locator(".trow", has_text="Bolt")
    row.locator('[data-step="1"]').click()
    page.wait_for_selector(".trow .stepper .num:text-is('2')")
    assert ("bolt", "mainboard", 2, "nonfoil") in world.expected()
    row.locator("[data-swap]").click()
    page.locator('.sheet [data-printing="bolt2"]').click()
    page.wait_for_selector(".trow [data-swap]:has-text('TST 2')")
    assert "bolt2" in [p for p, *_ in world.expected()]
    page.locator(".trow", has_text="Bears").locator("[data-cut]").click()
    page.wait_for_selector(".trow:has-text('Bears')", state="detached")
    assert [p for p, *_ in world.expected()] == ["bolt2"]


def test_the_stats_tab_shows_the_analysis_and_names_the_card_that_is_not_legal(world, visit):
    world.card("bolt", "Bolt", "Instant", cmc=2)
    world.card("banned", "Ancestral Recall", "Instant", legality="banned")
    world.card("mountain", "Mountain", "Basic Land — Mountain")
    world.deck(fmt="standard")
    world.plan(("bolt", 3, "mainboard"), ("banned", 1, "mainboard"), ("mountain", 4, "mainboard"))
    mana, valid = world.get("/api/deck-builder/1/mana-analysis"), world.get("/api/decks/1/validate")
    page = visit()
    assert page.locator("#facts .linkbtn").inner_text() == "1 not legal"
    page.locator("#facts .linkbtn").click()
    assert "Ancestral Recall" in page.locator("#p-legality").inner_text()
    assert [p["name"] for p in valid["problems"]] == ["Ancestral Recall"]
    assert page.locator("#p-curve .col .v").all_inner_texts() == [
        str(mana["curve"].get(str(k), 0)) for k in range(8)]
    assert f"{mana['land_count']} of {mana['recommended_lands']}" in page.locator("#p-lands h2").inner_text()
    assert page.locator("#p-colours .piprows .num").first.inner_text() == str(mana["pip_counts"]["R"]["count"])


def test_share_copies_the_collection_link_to_the_decks_cards(world, visit):
    world.card("bears", "Bears")
    world.card("bolt", "Bolt", "Instant")
    world.deck()
    world.plan(("bears", 1, "mainboard"), ("bolt", 1, "mainboard"))
    page = visit()
    _menu(page, "#more", "Copy a link")
    _toast(page, "Copied!")
    assert page.evaluate("window.copied") == ["https://deck.test/collection?cards=tst:1,tst:2&view=grid"]


def test_an_imported_list_shows_in_the_expected_list_and_its_completeness(world, visit):
    world.card("bears", "Bears")
    world.card("bolt", "Bolt", "Instant")
    world.deck("constructed", fmt="standard")
    world.own("bears", "mainboard")
    page = visit()
    _menu(page, "#more", "Import expected list")
    page.locator("#f-expected-list").fill("1 Bears (TST) 1\n1 Bolt (TST) 2")
    page.locator("#btn-import-expected-confirm").click()
    page.wait_for_selector(".sheet", state="detached")
    page.locator('#tabs [data-tab="stats"]').click()
    panel = page.locator("#p-expected")  # redrawn after the sheet has closed
    expect(panel).to_contain_text("1/2 present, 1 missing, 0 extra")
    expect(panel).to_contain_text("Bolt")


def test_materialize_is_offered_only_to_a_deck_that_is_not_constructed(world, visit):
    world.card("bears", "Bears")
    world.deck("ready")
    world.plan(("bears", 1, "mainboard"))
    world.own("bears")
    page = visit()
    _menu(page, "#more", "Build from my collection")
    _toast(page, "Matched 1 card(s).")
    assert world.get("/api/decks/1")["state"] == "constructed"
    page.locator("#more").click()
    assert page.locator(".popover [role=menuitem]", has_text="Build from my collection").count() == 0


def test_add_to_collection_adds_every_expected_card_and_warns_before_a_repeat(world, visit):
    world.card("bears", "Bears")
    world.card("bolt", "Bolt", "Instant")
    world.deck()
    world.plan(("bears", 2, "mainboard"), ("bolt", 1, "mainboard"))
    page = visit()
    _menu(page, "#more", "Add expected cards")
    _toast(page, "Added 3 card(s)")
    assert world.run("SELECT COUNT(*) FROM collection") == [(3,)]
    _menu(page, "#more", "Add expected cards")
    assert "Add another 3?" in page.locator(".sheet").inner_text()
    page.locator(".sheet [data-close]").click()
    page.wait_for_selector(".sheet", state="detached")
    assert world.run("SELECT COUNT(*) FROM collection") == [(3,)]
    _menu(page, "#more", "Add expected cards")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/acquire")):
        page.locator(".sheet #confirm").click()
    assert world.run("SELECT COUNT(*) FROM collection") == [(6,)]


def test_delete_asks_then_removes_the_deck_and_keeps_its_copies(world, visit):
    world.card("bears", "Bears")
    world.deck("constructed")
    world.own("bears", "mainboard")
    page = visit()
    asked = []
    page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
    _menu(page, "#more", "Delete deck")
    page.wait_for_url("https://deck.test/decks")
    assert asked == ['Delete "Burn"? Cards will be unassigned but not deleted.']
    assert world.run("SELECT COUNT(*) FROM decks") == [(0,)]
    assert world.run("SELECT COUNT(*) FROM collection") == [(1,)]


@pytest.mark.parametrize("confirm", [True, False])
def test_bling_lists_the_better_printing_and_swaps_only_when_confirmed(world, visit, confirm):
    world.card("plain", "Bears")
    world.card("fancy", "Bears", oracle="o-plain", border="borderless")
    world.deck("constructed")
    [plain] = world.own("plain", "mainboard")
    [fancy] = world.own("fancy")
    page = visit()
    _menu(page, "#more", "Bling")
    listed = page.locator("#swaps .row-x")
    listed.first.wait_for()
    assert listed.count() == 1
    assert "TST #1 → TST #2" in listed.inner_text() and "Borderless" in listed.inner_text()
    assert world.held() == [(plain, "mainboard")]
    page.locator(".sheet #confirm" if confirm else ".sheet [data-close]").click()
    page.wait_for_selector(".sheet", state="detached")
    if confirm:
        page.wait_for_selector(".trow .c-cn:has-text('0002')")
    assert world.held() == [(fancy if confirm else plain, "mainboard")]


@pytest.mark.parametrize("confirm", [True, False])
def test_release_keeps_the_deck_and_its_list_and_frees_the_copies(world, visit, confirm):
    world.card("bears", "Bears")
    world.deck("constructed")
    [copy] = world.own("bears", "mainboard")
    world.plan(("bears", 1, "mainboard"))
    page = visit()
    _menu(page, "#more", "Release the cards")
    page.locator(".sheet #confirm" if confirm else ".sheet [data-close]").click()
    if confirm:
        _toast(page, "Released 1 card(s).")
    assert world.held() == ([] if confirm else [(copy, "mainboard")])
    assert world.get("/api/decks/1")["state"] == ("ready" if confirm else "constructed")
    assert world.expected() == [("bears", "mainboard", 1, "nonfoil")]


def test_a_phone_keeps_every_action_under_the_dots_and_one_value_a_row(world, visit):
    world.card("bears", "A Very Long Card Name That Cannot Possibly Fit On One Phone Line")
    world.deck("ready")
    world.plan(("bears", 2, "mainboard"))
    page = visit(PHONE)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator(".phead .actions .btn:visible").all_inner_texts() == ["⋯"]
    page.locator("#more").click()
    items = " | ".join(page.locator(".sheet [role=menuitem]").all_inner_texts())
    for action in ["Add cards", "Edit list", "Deck details", "Copy a link", "Import expected", "Build from",
                   "Add expected", "Bling", "Release", "Delete"]:
        assert action in items, items
    page.keyboard.press("Escape")
    shown = page.locator(".trow > span:visible").evaluate_all("cells => cells.map(c => c.className)")
    assert shown == ["c-name", "c-mana ph"]


def test_a_columns_position_does_not_depend_on_the_names(browser, visit, world):
    offsets = []
    world.card("a", "Ox")
    world.deck()
    world.plan(("a", 1, "mainboard"))
    for name in ["Ox", "An Enormously Long Card Name " * 4]:
        world.run("UPDATE cards SET name = ?", name)
        page = visit()
        offsets.append(page.locator(".chead > span").evaluate_all("cs => cs.map(c => c.getBoundingClientRect().x)"))
    assert offsets[0] == offsets[1]


@pytest.mark.parametrize("viewport, rows", [(DESKTOP, 9), (PHONE, 8)])
def test_the_list_starts_above_the_fold(world, visit, viewport, rows):
    for i in range(12):
        world.card(f"c{i}", f"Card {i:02}")
    world.deck("constructed")
    for i in range(12):
        world.own(f"c{i}", "mainboard")
    page = visit(viewport)
    # the desktop image shows its ninth row cut by the fold: a row counts once its name is in view
    visible = page.locator(".trow .nm").evaluate_all(
        "ns => ns.filter(n => n.getBoundingClientRect().bottom <= innerHeight).length")
    assert visible >= rows


def test_the_page_wears_the_token_and_component_sheets(world, visit):
    world.deck()
    page = visit()
    assert page.locator('link[href="/static/tokens.css"]').count() == 1
    assert page.locator('link[href="/static/components.css"]').count() == 1


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE])
def test_mana_symbols_are_the_design_sources_sizes(world, visit, viewport):
    world.card("bolt", "Bolt")
    world.deck("constructed")
    world.own("bolt", "mainboard")
    page = visit(viewport)
    sizes = page.evaluate(
        """selectors => Object.fromEntries(selectors.map(selector => {
            let parent = document.body, node;
            for (const part of selector.split(' ')) {
                node = document.createElement(part.startsWith('h3') ? 'h3' : 'span');
                node.className = part.replace(/^h3/, '').replaceAll('.', ' ').trim();
                if (part === '.ms') node.className = 'ms ms-r ms-cost';
                parent.append(node);
                parent = node;
            }
            return [selector, getComputedStyle(node).fontSize];
        }))""",
        [".cost .ms", ".crow .cost .ms", ".chip .ms", ".pips .ms", ".colcards h3 .ms", ".oracle .ms"])
    assert sizes == {".cost .ms": "15px", ".crow .cost .ms": "13px", ".chip .ms": "14px",
                     ".pips .ms": "16px", ".colcards h3 .ms": "11px", ".oracle .ms": "13px"}
    assert page.locator(".trow .cost .ms").first.evaluate("n => getComputedStyle(n).fontSize") == "15px"


def test_bling_says_so_when_there_is_nothing_better(world, visit):
    world.card("bears", "Bears")
    world.deck("constructed")
    world.own("bears", "mainboard")
    page = visit()
    _menu(page, "#more", "Bling")
    page.locator(".sheet").filter(has_text="There are no better printings you own.").wait_for()


def test_a_copy_is_deleted_from_its_sheet_once_confirmed(world, visit):
    world.card("bears", "Bears")
    world.deck()
    world.plan(("bears", 1, "mainboard"))
    [copy] = world.own("bears")
    page = visit()
    page.on("dialog", lambda d: d.accept())
    _open_line(page, "Bears", "Creatures")
    page.locator(".sheet .copyrow").click()
    page.locator('.sheet [data-act="copymore"]').click()
    with page.expect_response(lambda r: r.request.method == "DELETE") as deleted:
        page.get_by_role("menuitem", name="Delete copy").click()
    assert deleted.value.status == 200
    assert world.run("SELECT COUNT(*) FROM collection WHERE id = ?", copy) == [(0,)]


def test_a_line_with_no_copy_cannot_be_stepped_down(world, visit):
    world.card("bears", "Bears")
    world.deck("constructed")
    world.plan(("bears", 1, "mainboard"))
    page = visit()
    page.locator("#edit").click()
    assert page.locator('.trow [data-step="-1"]').is_disabled()
    assert page.locator('.trow [data-step="1"]').is_enabled()


def test_adding_a_card_through_the_picker_plans_it(world, visit):
    world.card("bears", "Grizzly Bears")
    world.deck()
    world.own("bears")
    page = visit()
    page.locator("#addbtn").click()
    page.locator("#picker-search").fill("Grizzly")
    page.locator(".picker-card").click()
    page.locator("#btn-add-picker").click()
    page.wait_for_selector("#cards .trow")
    assert world.expected() == [("bears", "mainboard", 1, "nonfoil")]


def _enter_in_the_add_box(page, text):
    page.locator("#edit").click()
    page.locator("#add").fill(text)
    page.locator("#add").press("Enter")


def test_enter_in_the_add_box_gives_a_constructed_deck_a_free_copy(world, visit):
    world.card("bears", "Grizzly Bears")
    world.deck("constructed")
    copy_id, = world.own("bears")
    page = visit()
    _enter_in_the_add_box(page, "grizzly bears")
    _toast(page, "Added Grizzly Bears")
    assert world.held() == [(copy_id, "mainboard")]
    assert [name for _, name, _, _ in _lines(page)] == ["Grizzly Bears"]
    assert page.locator("#add").input_value() == ""
    assert page.locator("#add").evaluate("e => e === document.activeElement")
    assert page.locator(".sheet").count() == 0
    assert world.expected() == []


def test_enter_with_no_free_copy_plans_the_card_to_buy(world, visit):
    world.card("bears", "Grizzly Bears")
    world.deck("constructed")
    page = visit()
    _enter_in_the_add_box(page, "Grizzly Bears")
    _toast(page, "Added Grizzly Bears: planned to buy")
    assert world.expected() == [("bears", "mainboard", 1, "nonfoil")]
    assert [(name, standing) for _, name, _, standing in _lines(page)] == [("Grizzly Bears", "1 to buy")]


def test_enter_on_an_idea_deck_plans_one_more_of_the_card(world, visit):
    world.card("bears", "Grizzly Bears")
    world.deck()
    world.own("bears")
    world.plan(("bears", 1, "mainboard"))
    page = visit()
    _enter_in_the_add_box(page, "Grizzly Bears")
    _toast(page, "Added Grizzly Bears")
    assert world.expected() == [("bears", "mainboard", 2, "nonfoil")]
    assert world.held() == []


def test_enter_with_a_name_no_card_has_writes_nothing_and_keeps_the_text(world, visit):
    world.card("bears", "Grizzly Bears")
    world.deck()
    page = visit()
    _enter_in_the_add_box(page, "Black Lotus")
    _toast(page, "No card is named Black Lotus")
    assert world.expected() == []
    assert page.locator("#add").input_value() == "Black Lotus"


def _add_by_name(world, name):
    status, body = _request(world.path, "POST", "/api/decks/1/cards/by-name",
                            json.dumps({"name": name}).encode())
    return status, json.loads(body)


@pytest.mark.parametrize("typed, added", [
    ("shock", "Shock"),                                   # the exact name beats the longer one
    ("delver of secrets", "Delver of Secrets // Insect"),  # a front face is a name
    ("mage shock", "Shockmage"),                           # every word, as the search matches
    ("tst 3", "Delver of Secrets // Insect"),             # a set and collector number
])
def test_the_text_names_one_card(world, typed, added):
    world.card("shock", "Shock")
    world.card("mage", "Shockmage")
    world.card("delver", "Delver of Secrets // Insect")
    world.deck()
    status, body = _add_by_name(world, typed)
    assert (status, body.get("name")) == (200, added), body


@pytest.mark.parametrize("typed, refusal", [
    ("sho", "2 cards match sho (Shock, Shockmage): type the full name"),
    ("sh%ck", "No card is named sh%ck"),
    ("tst 99", "No card is named tst 99"),
])
def test_text_that_names_no_one_card_writes_nothing(world, typed, refusal):
    world.card("shock", "Shock")
    world.card("mage", "Shockmage")
    world.deck()
    assert _add_by_name(world, typed) == (409, {"error": refusal})
    assert world.expected() == []


def test_a_named_printing_is_the_free_copy_a_constructed_deck_takes(world):
    world.card("old", "Bolt")
    world.card("new", "Bolt", oracle="o-old")
    world.deck("constructed")
    _, wanted = world.own("old") + world.own("new")
    assert _add_by_name(world, "tst 2")[1]["copy_id"] == wanted


@pytest.mark.parametrize("planned", [False, True])
def test_a_copy_already_held_still_gets_one_more_to_buy(world, planned):
    world.card("bears", "Grizzly Bears")
    world.card("shock", "Shock")
    world.deck("constructed")
    world.own("bears", zone="mainboard")
    world.own("shock", zone="sideboard")
    if planned:
        world.plan(("shock", 1, "sideboard"))
    assert _add_by_name(world, "Grizzly Bears")[1]["to_buy"]
    assert world.expected() == [("bears", "mainboard", 2, "nonfoil"), ("shock", "sideboard", 1, "nonfoil")]
    assert world.get("/api/deck-builder/1")["plan"]["not_on_list"] == []


def test_a_free_copy_of_an_unlisted_card_goes_on_the_plan(world):
    world.card("bears", "Grizzly Bears")
    world.card("shock", "Shock")
    world.deck("constructed")
    world.plan(("shock", 1, "mainboard"))
    world.own("bears")
    assert _add_by_name(world, "Grizzly Bears")[0] == 200
    assert world.expected() == [("bears", "mainboard", 1, "nonfoil"), ("shock", "mainboard", 1, "nonfoil")]
    assert world.get("/api/deck-builder/1")["plan"]["not_on_list"] == []


def test_taking_a_free_copy_lists_only_that_one(world):
    world.card("bears", "Grizzly Bears")
    world.deck("constructed")
    world.own("bears", zone="mainboard", n=2)
    world.plan(("bears", 1, "mainboard"))
    world.own("bears")
    assert _add_by_name(world, "Grizzly Bears")[1]["copy_id"]
    assert world.expected() == [("bears", "mainboard", 2, "nonfoil")]
    assert len(world.get("/api/deck-builder/1")["plan"]["not_on_list"]) == 1


def test_each_add_with_no_free_copy_plans_one_more(world):
    world.card("bears", "Grizzly Bears")
    world.deck("constructed")
    world.plan(("bears", 1, "mainboard"))
    assert _add_by_name(world, "Grizzly Bears")[1]["to_buy"]
    assert world.expected() == [("bears", "mainboard", 2, "nonfoil")]


@pytest.mark.parametrize("owned", [0, 1])
def test_an_idea_deck_says_to_buy_only_when_no_copy_can_fill_the_line(world, owned):
    world.card("bears", "Grizzly Bears")
    world.deck()
    world.own("bears", n=owned)
    added = _add_by_name(world, "Grizzly Bears")[1]
    assert (added["copy_id"], added["to_buy"]) == (None, not owned)


def test_a_copy_on_order_is_not_a_free_copy(world):
    world.card("bears", "Grizzly Bears")
    world.deck("constructed")
    copy_id, = world.own("bears")
    world.run("UPDATE collection SET status = 'ordered' WHERE id = ?", copy_id)
    added = _add_by_name(world, "Grizzly Bears")[1]
    assert (added["copy_id"], added["to_buy"]) == (None, True)


def test_the_details_form_saves_the_name_format_and_commander(world, visit):
    world.card("aaa", "Aaa Chief", "Legendary Creature — Goblin")
    world.deck()
    world.plan(("aaa", 1, "mainboard"))
    page = visit()
    _menu(page, "#more", "Deck details")
    page.locator("#f-name").fill("Renamed")
    page.locator("#f-description").fill("why")
    page.locator("#f-commander").select_option("o-aaa|aaa")
    page.locator("#btn-save-deck").click()
    page.locator("h1", has_text="Renamed").wait_for()
    deck = world.get("/api/decks/1")
    assert (deck["name"], deck["description"], deck["commander_printing_id"]) == ("Renamed", "why", "aaa")
    assert "Aaa Chief" in page.locator("#commander").inner_text()


def test_a_buy_list_too_long_for_one_link_is_shown_as_parts(world, visit):
    for i in range(160):
        world.card(f"c{i}", f"A Very Long Planned Card Name Number {i:03}")
    world.deck()
    world.plan(*[(f"c{i}", 1, "mainboard") for i in range(160)])
    page = visit()
    page.locator("#buy").click()
    page.locator(".popover [role=menuitem]", has_text="TCGplayer").click()
    assert page.locator("#tcg-parts a").count() > 1


def test_the_builders_card_sheet_shows_the_flavor_text(builder):
    db, page = builder
    deck = _new_deck(db)
    _plan(db, deck, "1 Sol Ring (TST) ring")
    _sql(db, "UPDATE printings SET flavor_text = 'One ring to tap them.' WHERE printing_id = 'ring'")
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator("#table .trow .nm").click()
    page.locator(".sheet .oracle .flavor").filter(has_text="One ring to tap them.").wait_for()


def test_sorting_from_the_keyboard_keeps_the_focus_on_the_header(builder):
    db, page = builder
    deck = _new_deck(db)
    _plan(db, deck, "1 Sol Ring (TST) ring")
    page.goto(f"https://deck.test/deck-builder/{deck}")
    header = page.locator("#table .chead [data-sort='price']")
    header.focus()
    header.press("Enter")
    page.locator("#table [data-sort='price'][aria-sort='descending']:focus").wait_for()


def test_a_line_planned_twice_is_assigned_both_free_copies(builder):
    """A card a deck may hold several of (Relentless Rats): its own plan is not a second copy."""
    db, page = builder
    conn = sqlite3.connect(db)
    _own(conn, "bolt")
    conn.commit()
    conn.close()
    deck = _new_deck(db, commander_oracle_id="o-olivia")
    _plan(db, deck, "2 Lightning Bolt (TST) bolt")
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator('#table [data-line="assign"]').click()
    page.locator(".toast").filter(has_text="Assigned a free copy of Lightning Bolt").wait_for()
    assert _line(db, deck, "Lightning Bolt")["held"] == 2


def test_basics_the_free_copies_cannot_fill_are_said_on_a_deck_with_no_plan(builder):
    db, page = builder
    conn = sqlite3.connect(db)
    for _ in range(2):
        _own(conn, "plains")
    conn.commit()
    conn.close()
    deck = _new_deck(db)
    _sql(db, "UPDATE decks SET state_id = ? WHERE id = ?", DECK_STATE_CONSTRUCTED, deck)
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator('#basics [data-act="basics"]').click()
    page.locator('.sheet [data-basic="Plains"]').fill("5")
    page.locator("#f-save").click()
    page.locator("#refuse").filter(has_text="Only 2 of 5 Plains are free").wait_for()


def test_a_held_copy_off_the_plan_is_marked(builder):
    db, page = builder
    deck = _new_deck(db)
    _plan(db, deck, "1 Sol Ring (TST) ring")
    stone = _sql(db, "SELECT id FROM collection WHERE printing_id = 'stone'")[0][0]
    status, out = _call(db, "POST", f"/api/decks/{deck}/cards", {"collection_ids": [stone], "zone": "mainboard"})
    assert status == 200, out
    page.goto(f"https://deck.test/deck-builder/{deck}")
    page.locator('#table .trow:has-text("Mind Stone")').filter(has_text="Not on the plan").wait_for()


# ── Set basics to this split (sp-2xcijo) ──

SPLIT_BUTTON = "Set basics to this split"


def _split_world(world, state):
    """A deck of one red and one blue spell, so the split is Island and Mountain."""
    world.card("bolt", "Bolt", "Instant")
    world.card("opt", "Opt", "Instant")
    world.run("UPDATE cards SET mana_cost = '{U}' WHERE oracle_id = 'o-opt'")
    for pid, name in [("island", "Island"), ("mountain", "Mountain"), ("plains", "Plains")]:
        world.card(pid, name, f"Basic Land — {name}")
    world.deck(state, fmt="standard")


def _split(world):
    return {name: basic["count"] for name, basic in
            world.get("/api/deck-builder/1/mana-analysis")["basics_split"].items()}


def _planned(world):
    """What the mainboard plans of each card, by name."""
    return dict(world.run(
        "SELECT c.name, SUM(e.quantity) FROM deck_expected_cards e "
        "JOIN printings p ON p.printing_id = e.printing_id JOIN cards c ON c.oracle_id = p.oracle_id "
        "WHERE e.deck_id = 1 AND e.zone = 'mainboard' GROUP BY c.name"))


def _copies(world):
    """The mainboard copies the deck holds of each card, by name."""
    return dict(world.run(
        "SELECT c.name, COUNT(*) FROM deck_cards d JOIN printings p ON p.printing_id = d.printing_id "
        "JOIN cards c ON c.oracle_id = p.oracle_id WHERE d.deck_id = 1 AND d.zone = 'mainboard' "
        "AND d.collection_id IS NOT NULL GROUP BY c.name"))


def _edit_on_stats(page, phone=False):
    if phone:
        _menu(page, "#more", "Edit list")
    else:
        page.locator("#edit").click()
    page.locator('#tabs [data-tab="stats"]').click()
    return page.locator("#p-lands").get_by_role("button", name=SPLIT_BUTTON)


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE])
def test_the_split_button_is_there_only_while_editing(world, visit, viewport):
    _split_world(world, "idea")
    world.plan(("bolt", 1, "mainboard"), ("opt", 1, "mainboard"))
    page = visit(viewport)
    page.locator('#tabs [data-tab="stats"]').click()
    page.locator("#p-lands").wait_for()
    assert page.get_by_role("button", name=SPLIT_BUTTON).count() == 0
    button = _edit_on_stats(page, phone=viewport is PHONE)
    button.click(trial=True)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_setting_the_split_on_an_idea_deck_sets_the_plan(world, visit):
    _split_world(world, "idea")
    world.plan(("bolt", 1, "mainboard"), ("opt", 1, "mainboard"),
               ("mountain", 4, "mainboard"), ("plains", 2, "mainboard"))
    world.own("island", n=3)
    split = _split(world)
    assert set(split) == {"Island", "Mountain"}
    page = visit()
    _edit_on_stats(page).click()
    _toast(page, "Basics set: " + ", ".join(f"{n} {name}" for name, n in split.items()))
    planned = _planned(world)
    assert {name: planned[name] for name in split} == split
    assert planned["Plains"] == 2  # the split is silent on it
    assert _copies(world) == {}  # an idea deck changes its plan, not what is free
    # The panel still shows what was set, and the new land count.
    lands = page.locator("#p-lands")
    expect(lands.locator("h2")).to_contain_text(f"{sum(split.values()) + 2} of")
    assert _split(world) == split


def test_setting_the_split_releases_an_idea_decks_surplus_basics(world, visit):
    _split_world(world, "idea")
    world.plan(("bolt", 1, "mainboard"), ("opt", 1, "mainboard"), ("mountain", 30, "mainboard"))
    held = world.own("mountain", "mainboard", n=30)
    split = _split(world)
    assert split["Mountain"] < 30
    page = visit()
    _edit_on_stats(page).click()
    _toast(page, "Basics set:")
    assert [copy for copy, _ in world.held()] == held[:split["Mountain"]]
    assert {name: _planned(world)[name] for name in split} == split


@pytest.mark.parametrize("plan", [True, False])
def test_setting_the_split_on_a_constructed_deck_takes_free_copies_and_plans_the_rest(world, visit, plan):
    _split_world(world, "constructed")
    for pid in ["bolt", "opt"]:
        world.own(pid, "mainboard")
    world.own("mountain", "mainboard", n=30)
    world.own("plains", "mainboard", n=2)
    world.own("island", n=3)
    if plan:
        world.plan(("bolt", 1, "mainboard"), ("opt", 1, "mainboard"),
                   ("mountain", 30, "mainboard"), ("plains", 2, "mainboard"))
    split = _split(world)
    assert split["Mountain"] < 30 and split["Island"] > 3
    page = visit()
    _edit_on_stats(page).click()
    _toast(page, "Basics set:")
    assert _copies(world) == {"Bolt": 1, "Opt": 1, "Plains": 2, "Mountain": split["Mountain"], "Island": 3}
    assert {name: _planned(world)[name] for name in split} == split
    page.locator('#tabs [data-tab="cards"]').click()
    page.locator("#q").fill("Island")
    assert _lines(page) == [("Lands", "Island", "3", f"{split['Island'] - 3} to buy")]
    page.locator("#q").fill("")
    assert not [line for line in _lines(page) if line[3] == "not on list"]


def test_a_refused_split_says_the_servers_message_and_changes_nothing(world, visit):
    _split_world(world, "idea")
    world.run("UPDATE decks SET format = 'commander'")
    world.plan(("bolt", 70, "mainboard"), ("opt", 1, "mainboard"))
    plan = world.expected()
    page = visit()
    _edit_on_stats(page).click()
    _toast(page, "The deck would have")
    assert world.expected() == plan
