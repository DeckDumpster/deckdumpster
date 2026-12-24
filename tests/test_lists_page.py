"""The one index page of decks, cubes, binders, boxes, batches, sets and orders, and one deck group's.

Tier 1 -- the real `lists.html` and the scripts it names in Chromium with their API answered
by `page.route`, as `test_cube_page.py` does. A browser, because what is promised is what
the person sees and what their typing sends.

To run: uv run pytest tests/test_lists_page.py -v
"""

import datetime
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.cli.page_routes import match_page_route

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
ORIGIN = "http://lists.test"
NOW = datetime.datetime(2026, 6, 15, 19, 0, tzinfo=datetime.timezone.utc)
LONG = "Supercalifragilisticexpialidocious-Unbreakable-Container-Name " * 2
PATHS = ["/decks", "/cubes", "/binders", "/boxes", "/batches", "/sets", "/orders"]
CONTAINERS = ["/decks", "/cubes", "/binders", "/boxes"]

# Name order (A, B, C), value order (B, C, A), card order (C, A, B) and last-changed
# order (B, A, C) all differ.
ROWS = [
    {"id": 1, "name": "A", "total_value": 100.0, "card_count": 20, "updated_at": "2026-02-01T00:00:00Z"},
    {"id": 2, "name": "B", "total_value": 9.0, "card_count": 30, "updated_at": "2026-01-01T00:00:00Z"},
    {"id": 3, "name": "C", "total_value": 25.0, "card_count": 10, "updated_at": "2026-03-01T00:00:00Z"},
]


def _deck(row, **over):
    return {**row, "state": "idea", "format": "modern", "deck_colors": "R:3", "is_precon": False,
            "expected_card_count": 0, "deck_group": None, "deck_group_id": None, "cube_id": None,
            "cube_name": None, "description": None, "storage_location": None, **over}


DECKS = [_deck(r) for r in ROWS]
BINDERS = [{**r, "binder_type": "9-pocket", "slots_per_page": 9, "color": "blue",
            "storage_location": "shelf", "description": "trades"} for r in ROWS]
BOXES = [{**r, "description": "bulk"} for r in ROWS]
CUBES = [{**r, "description": "d", "storage_location": None, "source_rule": None, "packs": [],
          "held": r["id"], "to_buy": 3 - r["id"], "on_order": 0} for r in ROWS]


def _batch(bid, batch_type, **over):
    return {"id": bid, "name": None, "batch_type": batch_type, "card_count": bid, "deck_id": None,
            "deck_name": None, "set_code": None, "product_type": None, "notes": None,
            "created_at": f"2026-06-0{bid}T12:00:00Z", **over}


BATCHES = [_batch(4, "manual_id"), _batch(3, "csv_import", deck_name="Burn"),
           _batch(2, "ocr", set_code="fin"), _batch(1, "corner", name="Shoebox")]


def _set(code, set_type, released, owned=0, total=10, base=None, **over):
    return {"set_code": code, "set_name": f"Set {code}", "set_type": set_type, "released_at": released,
            "digital": 0, "base_set_size": base, "total_set_size": total,
            "owned_base": None if base is None else min(owned, base), "total_base": base,
            "owned_all": owned, "total_all": total, **over}


SETS = [_set("tok", "token", "2026-06-01", owned=9), _set("big", "expansion", "2025-03-01", owned=40, total=100),
        _set("one", "expansion", "2024-03-01", owned=1, total=1), _set("non", "core", "2024-01-01")]


def _order(oid, seller, delivery, ordered=1, shipping=None, source="tcgplayer"):
    return {"id": oid, "order_number": f"N-{oid}", "source": source, "seller_name": seller,
            "order_date": "2026-06-01", "total": 1234.5, "shipping_status": shipping,
            "estimated_delivery": delivery, "notes": None,
            "created_at": f"2026-06-01T00:00:0{oid}Z", "card_count": 2, "ordered_count": ordered}


# In the order GET /api/orders returns them (newest first).
ORDERS = [
    _order(7, "Undated", None),
    _order(6, "Vague", None, shipping="not_confirmed"),
    _order(5, "Yearless", None, source="cardkingdom"),
    _order(4, "Later", "2026-07-04"),
    _order(3, "DueToday", "2026-06-15"),
    _order(2, "Late", "2026-06-14", shipping="shipped"),
    _order(1, "Arrived", "2026-05-02", ordered=0),
]

DATA = {"/api/decks": DECKS, "/api/cubes": CUBES, "/api/binders": BINDERS, "/api/boxes": BOXES,
        "/api/batches": BATCHES, "/api/sets/index": SETS, "/api/orders": ORDERS, "/api/deck-groups": [],
        # Where "New group" lands: its own page, which reads the group.
        "/api/deck-groups/9": {"id": 9, "name": "Gauntlet", "description": None, "format": None,
                               "card_count": 0, "total_value": 0, "decks": []}}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def open_list(browser):
    contexts, errors = [], []

    def open_at(path, width=1200, data=None, writes=None, answers=None, asked=None):
        data = {**DATA, **(data or {})}

        def serve(route):
            req = route.request
            url = urlparse(req.url)
            if req.method != "GET":
                writes.append((req.method, url.path + (f"?{url.query}" if url.query else ""),
                               json.loads(req.post_data) if req.post_data else None))
                status, body = (answers or {}).get(url.path, (200, {"id": 9, "received": 1}))
                route.fulfill(status=status, json=body)
            elif match_page_route(url.path):
                index = match_page_route(url.path).template == "lists.html"
                route.fulfill(content_type="text/html",
                              body=(STATIC / "lists.html").read_bytes() if index else "<h1>Detail</h1>")
            elif url.path in (answers or {}):
                status, body = answers[url.path]
                route.fulfill(status=status, json=body)
            elif url.path in data:
                q = parse_qs(url.query).get("q", [None])[0]
                if asked is not None:
                    asked.append((url.path, q))
                # The server's search: here, the rows whose name is the query.
                body = [r for r in data[url.path] if r["name"].lower() == q.lower()] if q else data[url.path]
                route.fulfill(json=body)
            else:
                file = STATIC / url.path.removeprefix("/static/")
                if url.path.startswith("/static/") and file.is_file():
                    route.fulfill(content_type=_TYPES.get(file.suffix, "application/octet-stream"),
                                  body=file.read_bytes())
                else:
                    route.fulfill(status=404, body="")

        ctx = browser.new_context(viewport={"width": width, "height": 844}, timezone_id="America/Los_Angeles")
        contexts.append(ctx)
        p = ctx.new_page()
        p.clock.set_fixed_time(NOW)
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.route("**/*", serve)
        p.goto(f"{ORIGIN}{path}")
        p.wait_for_selector("#list > :not(.empty), #list .empty p")
        return p

    yield open_at
    for ctx in contexts:
        ctx.close()
    assert not errors, errors


def names(p):
    return p.locator("#list .trow a.nm, #list .itile h3").all_inner_texts()


def menu(p, label):
    p.locator("#viewmore").click()
    p.locator(".menu-list button", has_text=label).click()


def search(p, q):
    p.locator("#q").fill(q)


@pytest.mark.parametrize("path, first", [
    ("/decks", "/decks/1"), ("/cubes", "/cubes/1"), ("/binders", "/binders/1"), ("/boxes", "/boxes/1"),
    ("/batches", "/batches/4"), ("/sets", "/sets/big"), ("/orders", "/orders/7"),
])
def test_each_address_lists_its_own_kind_and_a_row_opens_its_page(open_list, path, first):
    p = open_list(path)
    assert p.locator(".phead h1").inner_text() == path[1:].capitalize()
    assert p.locator(".trow a.nm").first.get_attribute("href") == first
    p.locator(".trow").first.click(position={"x": 5, "y": 5})
    p.wait_for_url(f"**{first}")


def test_the_old_corner_batches_address_lists_batches(open_list):
    assert open_list("/corner-batches", data={}).locator(".phead h1").inner_text() == "Batches"


@pytest.mark.parametrize("path", CONTAINERS)
def test_every_container_list_sorts_by_the_common_fields_both_ways_and_keeps_the_choice(open_list, path):
    p = open_list(path)
    assert names(p) == ["A", "B", "C"]
    for label, first in (("Value", "ACB"), ("Cards", "BAC"), ("Last changed", "CAB")):
        menu(p, label)
        assert names(p) == list(first), label
        menu(p, label)
        assert names(p) == list(first)[::-1], label
    p.locator('.chead [data-sort="value"]').click()
    p.locator('[data-view="grid"]').click()
    p.reload()
    p.wait_for_selector(".itile")
    assert names(p) == ["A", "C", "B"]
    assert p.locator(".itile").first.get_attribute("href") == f"{path}/1"


@pytest.mark.parametrize("path", CONTAINERS)
def test_sort_and_view_are_kept_in_the_address_and_read_back(open_list, path):
    p = open_list(path)
    p.locator('.chead [data-sort="value"]').click()
    assert p.url.endswith(f"{path}?sort=value")
    p.locator('.chead [data-sort="value"]').click()
    assert p.url.endswith("?sort=value&sort_dir=asc")
    p.locator('[data-view="grid"]').click()
    assert p.url.endswith("?sort=value&sort_dir=asc&view=grid")
    search(p, "b")
    p.wait_for_url(lambda url: "sort=value" in url and "view=grid" in url and "q=b" in url)
    # A link opens the same, whatever this browser saved.
    p = open_list(f"{path}?sort=value")
    assert names(p) == ["A", "C", "B"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("view", ["list", "grid"])
def test_every_kind_fits_a_phone_with_long_names_and_its_menu_holds_the_actions(open_list, path, view):
    key = "/api/sets/index" if path == "/sets" else f"/api{path}"
    field = {"/sets": "set_name", "/orders": "seller_name"}.get(path, "name")
    data = {key: [{**r, field: LONG, **({"total_value": 1234567.89} if "total_value" in r else {})} for r in DATA[key]]}
    p = open_list(path, width=390, data=data)
    p.locator(f'[data-view="{view}"]').click()

    assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    buttons = p.locator(".phead .actions .btn:not(.btn-icon)")
    labels = buttons.all_text_contents()
    assert not any(buttons.nth(i).is_visible() for i in range(len(labels)))
    p.locator(".phead [aria-label=More]").click()
    held = p.locator(".menu-list [role=menuitem]").all_inner_texts()
    assert labels and set(labels) <= set(held)


@pytest.mark.parametrize("width", [1280, 390])
def test_five_colours_show_beside_the_whole_name_and_names_line_up(open_list, width):
    # Five main colours; three and two splashes; one; none.
    colours = ["W:5,U:5,B:5,R:5,G:5", "W:20,U:20,B:20,R:2,G:2", "R:3", ""]
    names_ = ["Dance of the Elements", "Turtle Power", "Burn", "Artifacts"]
    decks = [_deck(ROWS[0], id=i + 1, name=n, deck_colors=c) for i, (n, c) in enumerate(zip(names_, colours))]
    p = open_list("/decks", width=width, data={"/api/decks": decks})

    rows = p.locator(".trow").evaluate_all("""rows => rows.map(r => {
        const nm = r.querySelector('a.nm'), box = nm.getBoundingClientRect();
        const pips = [...r.querySelectorAll('.lead .ms')].map(e => e.getBoundingClientRect());
        return { name: nm.textContent, x: box.x, whole: nm.scrollWidth <= nm.clientWidth,
                 shown: pips.filter(b => b.width > 0).length,
                 clear: pips.every(b => b.right <= box.left) };
    })""")
    assert {r["name"]: r["shown"] for r in rows} == dict(zip(names_, [5, 5, 1, 0]))
    assert all(r["whole"] and r["clear"] for r in rows), rows
    assert len({r["x"] for r in rows}) == 1, rows


@pytest.mark.parametrize("path, noun", [
    ("/decks", "decks"), ("/cubes", "cubes"), ("/binders", "binders"), ("/boxes", "boxes"),
    ("/batches", "batches"), ("/sets", "sets"), ("/orders", "orders"),
])
def test_an_empty_list_says_so(open_list, path, noun):
    key = "/api/sets/index" if path == "/sets" else f"/api{path}"
    p = open_list(path, data={key: []})
    assert f"No {noun} yet." in p.locator("#list .empty").inner_text()


@pytest.mark.parametrize("path", CONTAINERS)
def test_containers_are_searched_by_the_server_and_the_query_stays_in_the_address(open_list, path):
    asked = []
    p = open_list(path, asked=asked)
    search(p, "b")
    expect(p.locator("#tcount")).to_have_text("1 of 3")
    assert names(p) == ["B"]
    assert (f"/api{path}", "b") in asked and p.url.endswith(f"{path}?q=b")
    p.reload()
    expect(p.locator("#tcount")).to_have_text("1 of 3")
    search(p, "zzz")
    p.locator(".empty button", has_text="Clear search").click()
    expect(p.locator(".trow")).to_have_count(3)


@pytest.mark.parametrize("q, found", [
    ("type:ocr", ["Batch #2"]), ("type:corner", ["Shoebox"]), ("type:csv_import", ["Batch #3"]),
    ("type:manual_id", ["Batch #4"]), ("s:fin", ["Batch #2"]), ("deck:burn", ["Batch #3"]),
    ("shoe", ["Shoebox"]), ("-type:ocr is:deck", []),
])
def test_batches_are_searched_by_their_terms(open_list, q, found):
    p = open_list(f"/batches?q={q}")
    assert names(p) == found


@pytest.mark.parametrize("q, sellers", [
    ("is:pending", ["Undated", "Vague", "Yearless", "Later", "DueToday", "Late"]),
    ("is:received", ["Arrived"]),
    ("is:overdue", ["Late"]),
    ("src:ck", ["Yearless"]),
    ('seller:"due to"', []),
    ("seller:duet", ["DueToday"]),
])
def test_orders_are_searched_by_their_terms(open_list, q, sellers):
    assert names(open_list(f"/orders?q={q}")) == sellers


@pytest.mark.parametrize("q, found", [
    ("t:core", ["Set non"]), ("year:2025", ["Set big"]), ("is:owned t:expansion", ["Set big", "Set one"]),
    ("tok", ["Set tok"]),
])
def test_sets_are_searched_by_their_terms_and_a_search_opens_folded_types(open_list, q, found):
    assert names(open_list(f"/sets?q={q}")) == found


def test_sets_are_grouped_by_type_in_rank_order_with_the_rarer_types_folded(open_list):
    p = open_list("/sets", data={"/api/sets/index": [_set("new", "some_future_type", "2026-08-24"), *SETS]})
    headings = p.locator(".tgroup h2")
    assert [h.split("\n")[0].rstrip("0123456789") for h in headings.all_inner_texts()] == [
        "Expansion", "Core", "Token", "Some Future Type"]
    assert names(p) == ["Set big", "Set one", "Set non"]
    p.locator("[data-fold]", has_text="Show 1").first.click()
    assert names(p) == ["Set big", "Set one", "Set non", "Set tok"]


def test_the_completion_sort_orders_by_share_not_by_count_and_no_meter_reads_nan(open_list):
    p = open_list("/sets?q=is:owned")
    menu(p, "Completion")
    menu(p, "None")
    assert names(p) == ["Set one", "Set tok", "Set big"]
    assert "NaN" not in p.locator("#list").inner_text()


def test_an_order_row_shows_what_is_stored_and_marks_only_a_late_pending_one_overdue(open_list):
    p = open_list("/orders")
    row = lambda seller: p.locator(".trow", has=p.get_by_role("link", name=seller, exact=True))  # noqa: E731
    expect(row("Later")).to_contain_text("Jul 4")
    expect(row("Late")).to_contain_text("Jun 14")
    expect(row("Late")).to_contain_text("$1,234.50")
    expect(row("Late")).not_to_contain_text("Shipped")
    expect(row("Vague")).not_to_contain_text("Shipping not confirmed")
    expect(p.locator(".trow.o-late").locator("a.nm")).to_have_text(["Late"])
    expect(p.locator(".trow button")).to_have_count(0)
    menu(p, "None")
    menu(p, "Expected delivery")
    assert names(p) == ["Arrived", "Late", "DueToday", "Later", "Undated", "Vague", "Yearless"]
    menu(p, "Newest")
    assert names(p) == [o["seller_name"] for o in ORDERS]


FILED = {"/api/decks": [_deck(ROWS[0], deck_group="Gauntlet", deck_group_id=5), _deck(ROWS[1], cube_id=7, cube_name="Vintage"),
                        _deck(ROWS[2]), _deck({**ROWS[1], "id": 4, "name": "D"}, cube_id=7, cube_name="Vintage")],
         "/api/deck-groups": [{"id": 5, "name": "Gauntlet"}, {"id": 6, "name": "Spare"}]}


def test_a_cubes_packs_and_a_deck_group_are_rows_that_open_in_place(open_list):
    p = open_list("/decks", data=FILED)
    assert names(p) == ["Gauntlet", "Spare", "Vintage", "C"]
    assert p.locator(".tgroup h2").all_inner_texts() == ["Cubes and groups\n3", "Modern\n1"]
    cube = p.locator(".trow.folder", has_text="Vintage")
    assert [cube.locator(c).inner_text() for c in (".tag", ".c-format", ".c-cards", ".c-price .num")] == ["Cube", "2 decks", "60", "$18.00"]
    assert cube.locator("a.nm").get_attribute("href") == "/cubes/7"
    group = p.locator(".trow.folder", has_text="Gauntlet")
    assert (group.locator(".tag").inner_text(), group.locator("a.nm").get_attribute("href")) == ("Group", "/deck-groups/5")
    deck = p.locator(".trow:not(.folder)").first
    assert abs(cube.bounding_box()["height"] - deck.bounding_box()["height"]) <= 2
    assert p.locator(".trow.folder", has_text="Spare").locator(".fold").is_disabled()

    fold = cube.get_by_role("button", name="Decks in Vintage")
    fold.click()
    assert names(p) == ["Gauntlet", "Spare", "Vintage", "B", "D", "C"]
    expect(fold).to_have_attribute("aria-expanded", "true")
    expect(fold).to_be_focused()
    edge = "e => e.querySelector('.txt, .lead').getBoundingClientRect().left"
    assert p.locator(".trow.filed").first.evaluate(edge) > p.locator(".trow", has_text="C").last.evaluate(edge)
    fold.click()
    assert names(p) == ["Gauntlet", "Spare", "Vintage", "C"]

    cube.locator(".c-cards").click()
    p.wait_for_url("**/cubes/7")


def test_a_search_shows_the_folders_with_a_match_open(open_list):
    p = open_list("/decks", data=FILED)
    p.locator("#q").fill("D")
    expect(p.locator(".trow")).to_have_count(2)
    assert names(p) == ["Vintage", "D"]
    assert p.locator(".fold").is_disabled()


def test_on_a_phone_a_folders_chevron_and_name_are_separate_targets(open_list):
    p = open_list("/decks", width=390, data=FILED)
    row = p.locator(".trow.folder", has_text="Vintage")
    fold, name = (row.locator(s).bounding_box() for s in (".fold", "a.nm"))
    assert min(fold["width"], fold["height"]) >= 44
    assert abs(row.bounding_box()["height"] - p.locator(".trow:not(.folder)").first.bounding_box()["height"]) <= 2
    assert fold["x"] + fold["width"] <= name["x"]
    assert row.locator(".under.u-phone").inner_text() == "2 decks"
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
    row.locator(".fold").click()
    assert names(p) == ["Gauntlet", "Spare", "Vintage", "B", "D", "C"]


def test_in_the_grid_a_folder_is_one_tile(open_list):
    p = open_list("/decks?view=grid", data=FILED)
    tile = p.locator(".itile.folder", has_text="Vintage")
    assert (tile.get_attribute("href"), tile.locator(".badge").all_inner_texts()) == ("/cubes/7", ["Cube", "2 decks"])
    assert p.locator(".itile:not(.folder) h3").all_inner_texts() == ["C"]


@pytest.mark.parametrize("path, button, fills, endpoint, body", [
    ("/binders", "New binder", {"#f-name": "Trades"}, "/api/binders",
     {"name": "Trades", "description": None, "color": None, "binder_type": None, "storage_location": None}),
    ("/boxes", "New box", {"#f-name": "Bulk"}, "/api/boxes", {"name": "Bulk", "description": None}),
    ("/decks", "New group", {"#g-name": "Gauntlet"}, "/api/deck-groups", {"name": "Gauntlet", "description": None}),
    ("/decks", "New deck", {"#f-name": "Burn"}, "/api/decks",
     {"name": "Burn", "format": None, "description": None, "deck_group": None, "state": "idea",
      "sleeve_color": None, "deck_box": None, "storage_location": None}),
    ("/cubes", "New cube", {"#nc-name": "Old border"}, "/api/cubes", {"name": "Old border", "description": ""}),
])
def test_each_new_form_creates_and_opens_what_it_made(open_list, path, button, fills, endpoint, body):
    writes = []
    p = open_list(path, writes=writes)
    p.locator(".phead .actions button", has_text=button).click()
    for selector, text in fills.items():
        p.locator(selector).fill(text)
    p.locator(".sheet .foot .btn-primary").click()

    made = "/deck-groups/9" if button == "New group" else f"{path}/9"
    p.wait_for_url(f"**{made}")
    assert writes == [("POST", endpoint, body)]


def test_recording_an_order_by_hand_posts_its_fields_and_lines(open_list):
    writes = []
    p = open_list("/orders", writes=writes)
    p.locator(".phead [aria-label=More]").click()
    p.locator(".menu-list button", has_text="Record an order by hand").click()
    p.locator("#o-seller").fill("Arts")
    p.locator("#o-lines").fill("1 Laboratory Maniac (ISD) 61 2.13")
    p.locator(".sheet .foot .btn-primary").click()

    p.wait_for_url("**/orders/9")
    assert writes == [("POST", "/api/orders", {
        "seller_name": "Arts", "source": "tcgplayer", "order_number": None, "order_date": "2026-06-15",
        "estimated_delivery": None, "total": None, "lines": "1 Laboratory Maniac (ISD) 61 2.13"})]


# ── One deck group ──

GROUP = {"id": 5, "name": "Gauntlet", "description": "Eight packs.", "format": "Jumpstart",
         "card_count": 60, "total_value": 4567.8, "decks": [_deck(r, deck_group="Gauntlet") for r in ROWS]}
GROUP_DATA = {"/api/deck-groups/5": GROUP, "/api/deck-groups": [{"id": 6, "name": "Spare"}, {"id": 5, "name": "Gauntlet"}]}


def more(p, label):
    p.locator(".phead [aria-label=More]").click()
    p.locator(".menu-list button", has_text=label).click()


def test_a_group_page_shows_its_crumb_totals_description_and_decks(open_list):
    p = open_list("/deck-groups/5", data=GROUP_DATA)
    assert p.locator(".phead .crumb a").get_attribute("href") == "/decks"
    assert p.locator(".phead h1").inner_text() == "Gauntlet"
    assert p.locator(".phead .stats span").all_inner_texts()[:3] == ["3 decks", "60 cards", "$4,567.80"]
    assert p.locator(".phead .statekey").all_inner_texts() == ["3\nidea"]
    assert p.locator(".phead .desc").inner_text() == "Eight packs."
    assert p.locator(".phead .actions .btn-primary").all_inner_texts() == ["New deck"]
    assert names(p) == ["A", "B", "C"]
    assert p.locator(".trow a.nm").first.get_attribute("href") == "/decks/1"


def test_a_deck_state_is_a_row_mark_and_a_count_in_the_key_not_a_column(open_list):
    decks = [_deck(ROWS[0], id=1, state="ready"), _deck(ROWS[0], id=2, name="Two", state="constructed"),
             _deck(ROWS[0], id=3, name="Three", state="constructed"), _deck(ROWS[0], id=4, name="Four", state="idea")]
    asked = []
    p = open_list("/decks", width=1054, data={"/api/decks": decks}, asked=asked)
    assert p.locator(".chead .c-state").count() == 0
    assert [t.replace("\n", " ") for t in p.locator(".phead .statekey").all_inner_texts()] == ["1 idea", "1 ready", "2 constructed"]
    assert p.locator(".trow.st-ready").count() == 1 and p.locator(".trow.st-idea").count() == 1
    assert p.locator(".trow.st-constructed").count() == 0

    p.locator(".statekey.st-ready").click()
    expect(p.locator("#q")).to_have_value("state:ready")
    p.locator(".statekey.st-ready").click()
    expect(p.locator("#q")).to_have_value("")


def test_a_group_is_searched_with_the_decks_terms(open_list):
    asked = []
    other = _deck({**ROWS[1], "id": 40})
    p = open_list("/deck-groups/5", data={**GROUP_DATA, "/api/decks": [_deck(ROWS[1]), {**other, "name": "B"}]},
                  asked=asked)
    search(p, "b")
    expect(p.locator("#tcount")).to_have_text("1 of 3")
    assert names(p) == ["B"] and ("/api/decks", "b") in asked


def test_a_group_fits_a_phone_and_its_menu_holds_every_action(open_list):
    group = {**GROUP, "name": LONG, "description": LONG, "decks": [{**d, "name": LONG} for d in GROUP["decks"]]}
    p = open_list("/deck-groups/5", width=390, data={**GROUP_DATA, "/api/deck-groups/5": group})

    assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not any(b.is_visible() for b in p.locator(".phead .actions .btn:not(.btn-icon)").all())
    p.locator(".phead [aria-label=More]").click()
    assert p.locator(".menu-list [role=menuitem]").all_inner_texts() == [
        "New deck", "Edit", "Release all decks…", "Delete group…"]


def test_an_empty_group_says_so(open_list):
    group = {**GROUP, "decks": [], "card_count": 0, "total_value": 0}
    p = open_list("/deck-groups/5", data={**GROUP_DATA, "/api/deck-groups/5": group})
    assert "No decks in this group yet." in p.locator("#list .empty").inner_text()
    assert p.locator(".phead .stats span").first.inner_text() == "0 decks"


def test_a_group_that_is_not_there_says_the_servers_refusal(browser):
    ctx = browser.new_context()
    p = ctx.new_page()

    def serve(route):
        path = urlparse(route.request.url).path
        if path == "/deck-groups/99":
            route.fulfill(content_type="text/html", body=(STATIC / "lists.html").read_bytes())
        elif path.startswith("/api/deck-groups/"):
            route.fulfill(status=404, json={"error": "Deck group not found"})
        elif path.startswith("/api/"):
            route.fulfill(json=[])
        else:
            file = STATIC / path.removeprefix("/static/")
            route.fulfill(content_type=_TYPES.get(file.suffix, "application/octet-stream"),
                          body=file.read_bytes() if file.is_file() else b"")

    p.route("**/*", serve)
    p.goto(f"{ORIGIN}/deck-groups/99")
    expect(p.locator("#list .empty")).to_contain_text("Deck group not found")
    ctx.close()


def test_a_new_deck_from_a_group_joins_that_group(open_list):
    writes = []
    p = open_list("/deck-groups/5", data=GROUP_DATA, writes=writes)
    p.locator(".phead .actions button", has_text="New deck").click()
    assert p.locator("#f-group").input_value() == "Gauntlet"
    p.locator("#f-name").fill("Fresh")
    p.locator(".sheet .foot .btn-primary").click()

    p.wait_for_url("**/decks/9")
    assert [(w[1], w[2]["deck_group"]) for w in writes] == [("/api/decks", "Gauntlet")]


def test_a_deck_imported_from_a_group_is_filed_in_it(open_list):
    writes = []
    p = open_list("/deck-groups/5", writes=writes, answers={"/api/precons/import": (201, {"deck": {"id": 12}})},
                  data={**GROUP_DATA, "/api/precons/sets": [{"set_code": "ltc", "set_name": "LTC", "deck_count": 1}],
                        "/api/precons/decks": [{"name": "Elven Council", "type": "Commander Deck", "main_count": 100}]})
    p.locator(".phead .actions button", has_text="New deck").click()
    p.locator('[data-mode="precon"]').click()
    p.locator("#f-set").select_option("ltc")
    p.locator("#f-deck").select_option("Elven Council")
    p.locator(".sheet .foot .btn-primary").click()

    p.wait_for_url("**/decks/12")
    assert writes[1] == ("PUT", "/api/decks/12", {"deck_group": "Gauntlet"})


def test_editing_a_group_saves_its_fields_and_stays(open_list):
    writes = []
    p = open_list("/deck-groups/5", data=GROUP_DATA, writes=writes)
    p.locator(".phead .actions button", has_text="Edit").click()
    assert p.locator("#g-format").input_value() == "Jumpstart"
    p.locator("#g-name").fill("Ladder")
    p.locator("#g-description").fill("")
    p.locator(".sheet .foot .btn-primary").click()

    expect(p.locator(".sheet")).to_have_count(0)
    assert writes == [("PUT", "/api/deck-groups/5", {"name": "Ladder", "description": None, "format": "Jumpstart"})]


def test_a_refused_edit_is_said_in_the_form(open_list):
    p = open_list("/deck-groups/5", data=GROUP_DATA, writes=[],
                  answers={"/api/deck-groups/5": (200, GROUP)})
    p.route("**/api/deck-groups/5", lambda r: r.fulfill(status=400, json={"error": "name is required"})
            if r.request.method == "PUT" else r.fallback())
    p.locator(".phead .actions button", has_text="Edit").click()
    p.locator(".sheet .foot .btn-primary").click()
    expect(p.locator(".sheet .err")).to_have_text("name is required")


def test_releasing_asks_first_then_releases_every_deck(open_list):
    writes = []
    p = open_list("/deck-groups/5", data=GROUP_DATA, writes=writes)
    more(p, "Release all decks…")
    assert not writes
    p.locator(".sheet .foot .btn-primary").click()

    expect(p.locator(".sheet")).to_have_count(0)
    assert writes == [("POST", "/api/deck-groups/5/release", {})]


@pytest.mark.parametrize("choice, mode", [(None, "ungroup"), ("Delete the decks too", "delete_decks")])
def test_deleting_a_group_takes_the_chosen_mode_and_returns_to_the_decks(open_list, choice, mode):
    writes = []
    p = open_list("/deck-groups/5", data=GROUP_DATA, writes=writes)
    more(p, "Delete group…")
    if choice:
        p.locator(".sheet label.choice", has_text=choice).click()
    p.locator(".sheet .foot .btn-danger").click()

    p.wait_for_url("**/decks")
    assert writes == [("DELETE", f"/api/deck-groups/5?decks={mode}", None)]
