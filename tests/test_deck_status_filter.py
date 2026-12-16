"""The deck page filters its list by status, as the cube page does.

The real `deck_builder.html` / `deck-builder.js` in Chromium, with `page.route`
answering from the real handler over a database built here: a deck that plans
Lightning Bolt and holds no copy of it, and holds a Grizzly Bears it does not plan.

To run: uv run pytest tests/test_deck_status_filter.py -v
"""

import io
import json
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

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
    page.goto(f"https://deck.test/deck-builder")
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
    ("idea", "Built from your collection: 1 card matched. 1 missing: Rhystic Study (1 short)"),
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
