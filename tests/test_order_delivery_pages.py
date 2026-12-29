"""Order detail is the design-system page over one order (sp-rxn5ys).

Tier 1 -- no container, no network. The real `order_detail.html` and the
scripts they name run in Chromium with `/api/orders*` answered by `page.route`, as
`test_cube_page.py` does. The clock is fixed, west of UTC, so "overdue" does not depend
on when or where the test runs.

A browser, because what is promised is what the person sees rendered and what their
typing sends; the repository's page tests have no lower level that runs a page's script.

To run: uv run pytest tests/test_order_delivery_pages.py -v
"""

import datetime
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.cli.page_routes import match_page_route
from tests.card_page_answer import card_page

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
ORIGIN = "http://mtgc.test"
NOW = datetime.datetime(2026, 6, 15, 19, 0, tzinfo=datetime.timezone.utc)


def _order(oid, seller, status, delivery, ordered=1):
    return {"id": oid, "order_number": f"N-{oid}", "source": "tcgplayer", "seller_name": seller,
            "order_date": "2026-06-01", "subtotal": 1.0, "shipping": 0.0, "tax": 0.0,
            "total": 1234.5, "shipping_status": status, "estimated_delivery": delivery,
            "notes": None, "created_at": f"2026-06-01T00:00:0{oid}Z",
            "card_count": 1, "ordered_count": ordered}


# In the order GET /api/orders returns them (newest first).
ORDERS = [
    _order(7, "Undated", None, None),
    _order(6, "Vague", "not_confirmed", None),
    _order(4, "Later", "shipped", "2026-07-04"),
    _order(3, "DueToday", "shipped", "2026-06-15"),
    _order(2, "Late", "shipped", "2026-06-14"),
    _order(1, "Arrived", "shipped", "2026-05-02", ordered=0),
]


def _copy(cid, name, **extra):
    return {"id": cid, "printing_id": f"p{cid}", "order_id": 2, "name": name, "set_code": "m10",
            "set_name": "Magic 2010", "collector_number": str(cid), "rarity": "common",
            "condition": "Near Mint", "finish": "nonfoil", "purchase_price": 1.0, "status": "ordered",
            "type_line": "Instant", "mana_cost": "{R}", "cmc": 1, "image_uri": "",
            "tcg_price": 2.5, "ck_price": 0.8, "ck_url": "", **extra}


class Server:
    def __init__(self):
        self.order = _order(2, "Late", "shipped", "2026-06-14")
        self.cards = [
            _copy(11, "Lightning Bolt"),
            _copy(12, "Sphinx of the Unreasonably Long Name // And Its Other Face",
                  type_line="Legendary Creature — Sphinx Wizard", mana_cost="{4}{U}{U}", cmc=6,
                  rarity="mythic", finish="foil", condition="Moderately Played",
                  purchase_price=1234.5, tcg_price=5000.0, ck_price=None),
        ]
        self.writes = []  # (method, path, body) of every request that changes something
        self.refusal = None  # the words every write is refused with
        self.puts = []
        self.hold_puts = False
        self.hold_adds = False
        self.held = []

    def answer(self, route):
        req = route.request
        url = urlparse(req.url)
        path = url.path
        if req.method != "GET" and path != "/api/ingest2/search-card":
            body = json.loads(req.post_data) if req.post_data else None
            self.writes.append((req.method, path, body))
            if path == "/api/orders/2" and req.method == "PUT":
                self.puts.append(body)
                if self.hold_puts:
                    self.held.append(route)
                    return
            if path == "/api/orders/2/add-card" and self.hold_adds:
                self.held.append(route)
                return
            if self.refusal:
                route.fulfill(status=409, content_type="application/json",
                              body=json.dumps({"error": self.refusal}))
                return
            self._json(route, self._write(req.method, path, body))
        elif path.startswith("/api/"):
            self._json(route, self._read(path))
        else:
            routed = match_page_route(path)
            file = STATIC / (routed.template if routed else path.removeprefix("/static/"))
            if not file.is_file():
                route.fulfill(status=404, body="")
                return
            kind = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
            route.fulfill(status=200, body=file.read_bytes(),
                          content_type=kind.get(file.suffix, "application/octet-stream"))

    def _json(self, route, body):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    def _write(self, method, path, body):
        if path == "/api/orders/2/receive":
            ids = (body or {}).get("card_ids") or [c["id"] for c in self.cards]
            arrived = [c for c in self.cards if c["id"] in ids and c["status"] == "ordered"]
            for c in arrived:
                c["status"] = "owned"
            return {"received": len(arrived)}
        copy_path = re.fullmatch(r"/api/collection/(\d+)", path)
        if copy_path:
            cid = int(copy_path[1])
            if method == "DELETE":
                self.cards = [c for c in self.cards if c["id"] != cid]
            else:
                named = {"name": "Shock", "collector_number": "99"} if "printing_id" in body else {}
                next(c for c in self.cards if c["id"] == cid).update(body, **named)
        return {"ok": True}

    def _read(self, path):
        if path == "/api/orders":
            return ORDERS
        if path == "/api/orders/2":
            return self.order
        if path == "/api/orders/2/cards":
            return self.cards
        if path == "/api/wishlist":
            return []
        return {}

    def card(self, route):
        """The card modal's read: the printing asked for, with the copies of it."""
        number = parse_qs(urlparse(route.request.url).query)["cn"][0]
        copies = [{**c, "seller_name": "Late"} for c in self.cards if c["collector_number"] == number]
        route.fulfill(json=card_page({**copies[0], "finishes": '["nonfoil","foil"]'}, copies, oracle_text="Deal 3 damage."))

    def search(self, route):
        route.fulfill(json={"candidates": [{
            "printing_id": "new", "name": "Shock", "set_code": "m10", "collector_number": "155",
            "image_uri": "", "owned": 0, "finishes": ["nonfoil"]}]})


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def page(browser, server):
    ctx = browser.new_context(timezone_id="America/Los_Angeles")
    p = ctx.new_page()
    p.clock.set_fixed_time(NOW)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.route("**/*", server.answer)
    p.route("**/api/ingest2/search-card", server.search)
    p.route("**/api/card/page?*", server.card)
    yield p
    ctx.close()
    assert errors == []


def _open(page, path="/orders/2"):
    page.goto(f"{ORIGIN}{path}")
    expect(page.locator(".ctable .trow").first).to_be_visible()


def _line(page, name):
    return page.locator(".ctable .trow", has_text=name)


def _edit(page):
    page.click(".phead .actions >> text=Edit")
    return page.locator(".sheet form")


def _save(page, sheet):
    sheet.locator("button", has_text="Save").click()


def _card_sheet(page, name="Lightning Bolt"):
    _line(page, name).locator(".c-name .nm").click()
    expect(page.locator(".sheet .cardsheet")).to_be_visible()
    return page.locator(".sheet")


def _more(page, label):
    page.click(".phead [aria-label=More]")
    page.locator(".menu-list button", has_text=label).click()


def _receive_all(page):
    page.click(".phead >> text=/^Receive \\d+$/")
    page.locator(".sheet button", has_text="Receive").click()
    expect(page.locator("#receipt .ostatus")).to_contain_text(re.compile("All \\d+ arrived"))


def test_order_detail_is_built_on_the_shared_parts():
    html = (STATIC / match_page_route("/orders/2").template).read_text()
    for sheet in ("tokens.css", "components.css", "card-entry.css"):
        assert f'href="/static/{sheet}"' in html
    for script in ("components.js", "card-parts.js", "card-table.js", "card-entry.js"):
        assert f'src="/static/{script}"' in html


def test_order_detail_receives_one_copy_and_then_the_rest(page, server):
    _open(page)
    expect(page.locator(".site .section")).to_have_text("Orders")
    expect(page.locator(".phead h1")).to_have_text("Late")
    expect(page.locator(".phead .stats")).to_contain_text("Ordered Jun 1")
    expect(page.locator(".phead .stats")).not_to_contain_text("2026")
    expect(page.locator(".phead .stats")).not_to_contain_text("N-2")  # the number is in Order details
    expect(page.locator(".odetails dt:text-is('Order number') + dd")).to_have_text("N-2")
    expect(page.locator(".phead .stats")).to_contain_text("2 cards")
    sheet = _card_sheet(page)
    expect(sheet.locator(".here h2")).to_have_text("On Late’s order")
    sheet.locator("button", has_text="Mark arrived").click()
    expect(sheet.locator("button", has_text="Mark arrived")).to_have_count(0)  # the modal stays, and follows
    page.keyboard.press("Escape")
    assert server.writes == [("POST", "/api/orders/2/receive", {"card_ids": [11]})]
    expect(_line(page, "Lightning Bolt")).not_to_have_class(re.compile("o-way"))
    expect(_line(page, "Sphinx")).to_have_class(re.compile("o-way"))
    expect(page.locator("#receipt .ostatus")).to_contain_text("1 of 2 arrived · overdue")
    page.click(".phead >> text=Receive 1")
    assert len(server.writes) == 1  # asks first
    page.locator(".sheet button", has_text="Receive 1").click()
    expect(page.locator("#receipt .ostatus")).to_have_text("All 2 arrived")
    assert server.writes[1] == ("POST", "/api/orders/2/receive", None)
    expect(page.locator(".phead >> text=/^Receive/")).to_have_count(0)


def test_order_detail_shows_stored_dates_and_saves_only_what_changed(page, server):
    server.order.update(order_date="2026-12-14", estimated_delivery="2026-12-29")
    _open(page)
    sheet = _edit(page)
    expect(sheet.locator("[name=order_date]")).to_have_value("2026-12-14")
    expect(sheet.locator("[name=estimated_delivery]")).to_have_value("2026-12-29")
    sheet.locator("[name=notes]").fill("signed for")
    _save(page, sheet)
    expect(page.locator(".odetails dt:text-is('Notes') + dd")).to_have_text("signed for")
    assert server.puts == [{"notes": "signed for"}]


def test_order_detail_says_the_status_in_words_and_stores_a_cleared_field_and_a_zero(page, server):
    _open(page)
    expect(page.locator("#receipt .ostatus")).to_contain_text("Overdue")
    expect(page.locator("#receipt .ostatus")).to_contain_text("expected Jun 14")
    sheet = _edit(page)
    sheet.locator("[name=shipping_status]").select_option("canceled")
    sheet.locator("[name=tax]").fill("")
    sheet.locator("[name=total]").fill("0")
    _save(page, sheet)
    expect(page.locator("#receipt .ostatus")).to_have_text("Canceled")  # no date, no tracking link
    expect(page.locator(".odetails dt:text-is('Total') + dd")).to_have_text("$0.00")
    assert server.puts == [{"shipping_status": "canceled", "tax": None, "total": 0}]


def test_order_detail_marks_overdue_until_the_day_moves_or_the_order_arrives(page, server):
    _open(page)
    expect(page.locator("#receipt .ostatus")).to_contain_text("Overdue")
    sheet = _edit(page)
    sheet.locator("[name=estimated_delivery]").fill("2026-06-30")
    _save(page, sheet)
    expect(page.locator("#receipt .ostatus")).to_contain_text("On the way")
    expect(page.locator("#receipt .ostatus")).to_contain_text("expected Jun 30")
    expect(page.locator("#receipt .ostatus")).not_to_contain_text("Overdue")
    assert server.puts == [{"estimated_delivery": "2026-06-30"}]
    sheet = _edit(page)
    sheet.locator("[name=estimated_delivery]").fill("2026-06-01")
    _save(page, sheet)
    expect(page.locator("#receipt .ostatus")).to_contain_text("Overdue")
    _receive_all(page)
    expect(page.locator("#receipt .ostatus")).not_to_contain_text("Overdue")


def test_order_detail_shows_a_refused_save_and_keeps_the_stored_overdue_mark(page, server):
    server.refusal = "database is locked"
    _open(page)
    sheet = _edit(page)
    sheet.locator("[name=estimated_delivery]").fill("2026-06-30")
    _save(page, sheet)
    expect(page.locator(".toast")).to_have_text("database is locked")
    expect(page.locator("#receipt .ostatus")).to_contain_text("Overdue")


def test_order_detail_sends_a_second_save_only_after_the_first_answers(page, server):
    # Each PUT rewrites every column of the order, so two in flight can undo one another.
    server.hold_puts = True
    _open(page)
    sheet = _edit(page)
    sheet.locator("[name=notes]").fill("first")
    with page.expect_request(lambda r: r.method == "PUT"):
        _save(page, sheet)
    sheet.locator("[name=notes]").fill("second")
    _save(page, sheet)
    page.evaluate("1")  # a round trip, so the route handler has been dispatched
    assert server.puts == [{"notes": "first"}]
    server.hold_puts = False
    with page.expect_response(lambda r: r.request.method == "PUT" and "second" in r.request.post_data):
        server.held.pop().fulfill(status=200, content_type="application/json", body='{"ok": true}')
    assert server.puts == [{"notes": "first"}, {"notes": "second"}]


def test_order_detail_rows_show_each_copy_and_search_is_the_only_filter(page, server):
    server.cards[0]["status"] = "owned"
    _open(page)
    sphinx = _line(page, "Sphinx")
    for text in ("Legendary Creature", "Sphinx", "$1,234.50", "$5,000.00", "0012", "MP"):
        expect(sphinx).to_contain_text(text)
    expect(sphinx.locator(".c-mana .cost")).to_have_attribute("aria-label", "{4}{U}{U}")
    expect(_line(page, "Lightning Bolt")).not_to_have_class(re.compile("o-way"))
    page.fill("#q", "is:ordered")
    expect(page.locator(".ctable .trow")).to_have_count(1)
    expect(sphinx).to_be_visible()
    page.fill("#q", "is:arrived")
    expect(page.locator(".ctable .trow .nm")).to_have_text(["Lightning Bolt"])
    expect(page.locator("select")).to_have_count(0)


def test_order_detail_columns_start_at_the_same_place_in_every_row(page):
    _open(page)
    lefts = page.locator(".ctable .trow").evaluate_all(
        "rows => rows.map(r => [...r.children].map(c => Math.round(c.getBoundingClientRect().left)))")
    assert len(lefts) == 2 and lefts[0] == lefts[1]


def test_order_detail_saves_a_copys_fields_from_its_card_modal(page, server):
    _open(page)
    sheet = _card_sheet(page)
    sheet.locator("[data-edit=condition]").select_option("Damaged")
    expect(_line(page, "Lightning Bolt")).to_contain_text("DMG")
    sheet.locator("[data-edit=finish]").select_option("foil")
    expect(_line(page, "Lightning Bolt").locator(".tag")).to_have_text("F")
    sheet.locator("[data-edit=purchase_price]").fill("0")
    sheet.locator("[data-edit=purchase_price]").press("Tab")
    expect(_line(page, "Lightning Bolt")).to_contain_text("$0.00")
    assert server.writes == [("PUT", "/api/collection/11", {"condition": "Damaged"}),
                             ("PUT", "/api/collection/11", {"finish": "foil"}),
                             ("PUT", "/api/collection/11", {"purchase_price": 0})]


def test_order_detail_shows_a_refused_copy_change_and_what_is_stored(page, server):
    server.refusal = "copy 11 has no such finish"
    _open(page)
    sheet = _card_sheet(page)
    sheet.locator("[data-edit=finish]").select_option("foil")
    expect(page.locator(".toast")).to_have_text("copy 11 has no such finish")
    expect(sheet.locator("[data-edit=finish]")).to_have_value("nonfoil")


def test_order_detail_replaces_and_removes_a_copy(page, server):
    _open(page)
    _card_sheet(page).locator('[data-do="more"]').click()
    page.get_by_role("menuitem", name="Replace with another card…").click()
    page.locator(".sheet [name=q]").fill("Shock")
    page.locator("#search-dropdown .ac-item").click()
    expect(page.locator(".scrim")).to_have_count(0)
    assert server.writes == [("PUT", "/api/collection/11", {"printing_id": "new"})]
    _card_sheet(page, "Sphinx").locator('[data-do="more"]').click()
    page.get_by_role("menuitem", name="Delete copy…").click()
    page.locator(".sheet-form").get_by_role("button", name="Delete").click()
    expect(page.locator(".ctable .trow")).to_have_count(1)
    assert server.writes[1] == ("DELETE", "/api/collection/12", None)


def test_order_detail_adds_a_card_with_its_condition_and_price(page, server):
    _open(page)
    _more(page, "Add a card")
    sheet = page.locator(".sheet form")
    add = sheet.locator("button", has_text="Add to order")
    expect(add).to_be_disabled()
    expect(sheet.locator("[name=q]")).to_have_attribute("placeholder", "Search printings: name, or SET number")
    sheet.locator("[name=q]").fill("Shock")
    page.locator("#search-dropdown .ac-item").click()
    sheet.locator("[name=condition]").select_option("Lightly Played")
    sheet.locator("[name=price]").fill("2.25")
    add.click()
    expect(page.locator(".scrim")).to_have_count(0)
    assert server.writes == [("POST", "/api/orders/2/add-card", {
        "printing_id": "new", "condition": "Lightly Played", "purchase_price": 2.25})]


def test_order_detail_adds_one_copy_however_often_add_is_pressed(page, server):
    server.hold_adds = True
    _open(page)
    _more(page, "Add a card")
    sheet = page.locator(".sheet form")
    sheet.locator("[name=q]").fill("Shock")
    page.locator("#search-dropdown .ac-item").click()
    add = sheet.locator("button", has_text="Add to order")
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/add-card")):
        add.click()
    expect(add).to_be_disabled()
    sheet.locator("[name=price]").press("Enter")
    page.evaluate("1")
    assert len(server.writes) == 1
    server.held.pop().fulfill(status=409, content_type="application/json", body='{"error": "database is locked"}')
    expect(page.locator(".toast")).to_have_text("database is locked")
    expect(add).to_be_enabled()


def test_order_detail_copies_the_card_list_counting_copies_alike(page, server):
    page.add_init_script(
        "Object.defineProperty(navigator, 'clipboard', {value: {writeText: async t => { window.copied = t; }}})")
    server.cards.append(_copy(13, "Lightning Bolt", collector_number="11"))
    _open(page)
    _more(page, "Copy the card list")
    expect(page.locator(".toast")).to_have_text("Copied 3 cards")
    assert page.evaluate("window.copied") == (
        "2 Lightning Bolt (M10) 11\n1 Sphinx of the Unreasonably Long Name // And Its Other Face (M10) 12")


def test_order_detail_groups_and_sorts_from_the_menu_and_the_column_heads(page, server):
    server.cards[0]["status"] = "owned"
    _open(page)
    names = page.locator(".ctable .trow .nm")
    bolt, sphinx = "Lightning Bolt", re.compile("^Sphinx")
    expect(names).to_have_text([bolt, sphinx])
    page.click(".ctable .chead button[data-sort=name]")
    expect(names).to_have_text([sphinx, bolt])
    page.click("#viewmore")
    page.locator(".menu-list button", has_text="Price paid").click()
    expect(names).to_have_text([sphinx, bolt])
    page.click(".ctable .chead button[data-sort=paid]")
    expect(names).to_have_text([bolt, sphinx])
    page.click("#viewmore")
    page.locator(".menu-list button", has_text="Standing").first.click()
    expect(page.locator("#cards")).to_contain_text(re.compile("On the way[\\s\\S]*Arrived"))
    expect(names).to_have_text([sphinx, bolt])


#: What the preview asks for; a List row's thumbnail asks for the /small/ one.
IMAGE = "https://img.test/normal/bolt.jpg"


def _peeks_at_the_row_with_an_image(page):
    """Lightning Bolt has IMAGE; the Sphinx has an empty image_uri."""
    _line(page, "Lightning Bolt").locator(".nm").hover()
    expect(page.locator(".peek .frame img")).to_have_attribute("src", IMAGE)
    _line(page, "Sphinx").locator(".nm").hover()
    expect(page.locator(".peek")).to_have_count(0)


def test_order_detail_shows_its_cards_as_a_list_compact_rows_or_tiles(page, server):
    server.cards[0]["image_uri"] = IMAGE
    _open(page)
    height = lambda: page.locator(".ctable .trow").first.bounding_box()["height"]
    listed = height()
    _peeks_at_the_row_with_an_image(page)
    page.click("#view [data-view=compact]")
    expect(page.locator(".ctable .trow")).to_have_count(2)
    assert height() < listed
    _peeks_at_the_row_with_an_image(page)
    page.click("#view [data-view=grid]")
    expect(page.locator(".ctable")).to_have_count(0)
    expect(page.locator(".tile[data-i]")).to_have_count(2)
    page.locator(".tile[data-i]").first.hover()
    expect(page.locator(".peek")).to_have_count(0)
    page.locator(".tile[data-i]").first.click()
    expect(page.locator(".sheet .cardsheet")).to_be_visible()


def test_order_detail_deletes_only_an_order_with_nothing_on_the_way(page, server):
    _open(page)
    _more(page, "Delete order")
    sheet = page.locator(".sheet")
    expect(sheet).to_contain_text("2 of its cards are still on the way")
    expect(sheet.locator("button", has_text="Delete order")).to_be_disabled()
    sheet.locator("button", has_text="Cancel").click()
    _receive_all(page)
    _more(page, "Delete order")
    page.locator(".sheet button", has_text="Delete order").click()
    page.wait_for_url(f"{ORIGIN}/orders")
    assert server.writes[-1] == ("DELETE", "/api/orders/2", None)


def _token(page, name):
    """The computed colour a token paints in the page's theme."""
    return page.evaluate(
        "name => { const d = document.body.appendChild(document.createElement('div'));"
        " d.style.color = `var(${name})`; const c = getComputedStyle(d).color; d.remove(); return c; }",
        name)


def _style(page, selector, prop):
    return page.locator(selector).first.evaluate(
        "(el, prop) => getComputedStyle(el)[prop]", prop)


@pytest.mark.parametrize("theme,bg", [("light", "rgb(247, 247, 248)"), ("dark", "rgb(15, 16, 18)")])
def test_order_detail_and_its_card_dropdown_follow_the_theme(page, theme, bg):
    page.add_init_script(f"localStorage.setItem('dd-theme', '{theme}')")
    _open(page)
    assert _style(page, "body", "backgroundColor") == bg
    _more(page, "Add a card")
    page.locator(".sheet [name=q]").fill("Shock")
    expect(page.locator("#search-dropdown .ac-item")).to_be_visible()
    assert _style(page, "#search-dropdown", "backgroundColor") == _token(page, "--surface")
    assert _style(page, "#search-dropdown", "borderLeftColor") == _token(page, "--border")
    assert _style(page, "#search-dropdown .ac-label", "color") == _token(page, "--text")
    assert _style(page, "#search-dropdown .ac-meta", "color") == _token(page, "--text-muted")


#: The dropdown as card-entry.js writes it, one of each part.
DROPDOWN = """() => document.body.insertAdjacentHTML('beforeend', `<div class="ac-dropdown open" id="probe">
  <div class="ac-item"><span class="ac-label">a</span><span class="ac-hint">b</span><span class="ac-cat">c</span></div>
  <div class="ac-item ac-card"><img class="ac-img" alt=""><span class="ac-text"><span class="ac-label">d</span>
    <span class="ac-meta">e</span></span><span class="ac-actions"><button class="ac-action">f</button></span></div>
  <div class="ac-note">g</div></div>`)"""
TODAY = {
    ("", "backgroundColor"): "rgb(22, 33, 62)",
    ("", "borderLeftColor"): "rgb(15, 52, 96)",
    ("", "borderBottomLeftRadius"): "6px",
    ("", "borderTopLeftRadius"): "0px",
    (".ac-item", "fontSize"): "13.6px",
    (".ac-label", "color"): "rgb(224, 224, 224)",
    (".ac-hint", "color"): "rgb(136, 136, 136)",
    (".ac-hint", "fontSize"): "12px",
    (".ac-cat", "color"): "rgb(233, 69, 96)",
    (".ac-cat", "fontSize"): "11.2px",
    (".ac-img", "borderTopLeftRadius"): "3px",
    (".ac-meta", "color"): "rgb(136, 136, 136)",
    (".ac-action", "color"): "rgb(224, 224, 224)",
    (".ac-action", "backgroundColor"): "rgb(26, 26, 46)",
    (".ac-action", "borderTopColor"): "rgb(15, 52, 96)",
    (".ac-action", "borderTopLeftRadius"): "4px",
    (".ac-action", "fontSize"): "12px",
    (".ac-note", "color"): "rgb(136, 136, 136)",
    (".ac-note", "fontSize"): "12.8px",
}


@pytest.mark.parametrize("path", [
    "/binders/1", "/boxes/1", "/collection", "/cubes/1", "/deck-builder/1", "/disambiguate", "/recent"])
def test_the_card_dropdown_looks_as_before_on_a_page_outside_the_tokens(browser, server, path):
    # The stylesheets alone decide this, so the page's scripts stay off.
    ctx = browser.new_context(java_script_enabled=False)
    page = ctx.new_page()
    page.route("**/*", server.answer)
    page.goto(f"{ORIGIN}{path}")
    if page.locator('link[href*="tokens.css"]').count():
        pytest.skip('this page is on the design tokens now')
    page.evaluate(DROPDOWN)
    shown = {(part, prop): _style(page, f"#probe {part}".strip(), prop) for part, prop in TODAY}
    ctx.close()
    assert shown == TODAY


def test_order_detail_on_a_phone_fits_keeps_its_actions_in_the_menu_and_one_price_a_row(
        page, browser, server):
    server.cards[0]["image_uri"] = IMAGE
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    expect(page.locator(".phead .actions >> text=Edit")).to_be_hidden()
    page.click(".phead [aria-label=More]")
    expect(page.locator(".menu-list button")).to_have_text(
        ["Receive 2", "Edit", "Add a card…", "Copy the card list", "Delete order…"])
    for row in page.locator(".ctable .trow").all():
        assert row.inner_text().count("$") == 1
    # A mouse sees the card; a touch screen neither shows it nor asks for it.
    page.keyboard.press("Escape")
    expect(page.locator(".menu-list")).to_have_count(0)
    _line(page, "Lightning Bolt").locator(".nm").hover()
    expect(page.locator(".peek")).to_have_count(1)
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    touch = ctx.new_page()
    asked = []
    touch.on("request", lambda r: asked.append(r.url))
    touch.route("**/*", server.answer)
    touch.route("**/api/card/page?*", server.card)
    _open(touch)
    name = _line(touch, "Lightning Bolt").locator(".nm")
    name.hover()
    expect(touch.locator(".peek")).to_have_count(0)
    assert IMAGE not in asked
    name.tap()
    expect(touch.locator(".sheet .cardsheet")).to_be_visible()
    expect(touch.locator(".peek")).to_have_count(0)
    ctx.close()


def test_every_link_takes_its_colour_from_the_theme(page, server):
    server.order.update(tracking_url="https://track.test/1")
    _open(page)
    page.evaluate("document.body.insertAdjacentHTML('beforeend', '<a id=probe href=#>x</a>')")
    assert _style(page, "#probe", "color") == _style(page, "body", "color")
    assert _style(page, "#receipt .ostatus a", "color") == _token(page, "--text")


def test_order_detail_merges_identical_copies_and_acts_on_one(page, server):
    server.cards = [_copy(11, "Lightning Bolt", printing_id="p"), _copy(12, "Lightning Bolt", printing_id="p"),
                    _copy(13, "Lightning Bolt", printing_id="p", condition="Damaged"),
                    _copy(14, "Lightning Bolt", printing_id="p", purchase_price=2.0)]
    _open(page)
    rows = page.locator(".ctable .trow")
    expect(rows).to_have_count(3)
    quantities = [int(q) for q in rows.locator(".c-qty").all_inner_texts()]
    assert sorted(quantities) == [1, 1, 2] and sum(quantities) == 4
    expect(page.locator(".phead .stats")).to_contain_text("4 cards")
    page.fill("#q", "is:ordered")
    expect(page.locator("#tcount")).to_contain_text("4 of 4")
    page.fill("#q", "")
    merged = rows.filter(has=page.locator(".c-qty .num", has_text="2"))
    merged.locator(".nm").click()
    page.locator(".sheet button", has_text="Mark arrived").first.click()
    expect(page.locator("#receipt .ostatus")).to_contain_text("1 of 4 arrived")
    page.keyboard.press("Escape")
    assert len(server.writes) == 1 and server.writes[0][1] == "/api/orders/2/receive"
    expect(page.locator("#receipt .ostatus")).to_contain_text("1 of 4 arrived")
    expect(page.locator(".ctable .trow.o-way")).to_have_count(3)
    page.click("#view [data-view=grid]")
    expect(page.locator(".tile[data-i]")).to_have_count(4)


def test_order_detail_status_line_for_each_state(page, server):
    status = page.locator("#receipt .ostatus")
    server.order.update(shipping_status="not_confirmed", estimated_delivery="2026-06-30")
    _open(page)
    expect(status).to_contain_text("Not shipped yet")
    expect(status).to_contain_text("expected Jun 30")
    expect(page.locator("#receipt .odone")).to_have_count(0)
    server.order.update(shipping_status="canceled")
    page.reload()
    expect(status).to_have_text("Canceled")
    server.order.update(shipping_status="shipped", tracking_number="9400", tracking_url="https://track.test/9400")
    page.reload()
    expect(status.locator("a")).to_have_attribute("href", "https://track.test/9400")
    expect(page.locator(".odetails dt:text-is('Tracking number') + dd")).to_have_text("9400")
    assert "9400" not in status.inner_text() + page.locator(".phead").inner_text()
    server.cards = [_copy(11, "Lightning Bolt", status="owned")]
    page.reload()
    expect(status).to_have_text("Arrived")
    expect(page.locator("#receipt.odone")).to_have_count(1)
    server.cards = []
    page.reload()
    expect(status).to_have_text("No cards")
    expect(page.locator("#receipt.odone")).to_have_count(0)


def test_order_detail_names_its_source_as_the_link_out(page, server):
    server.order.update(source="cardkingdom", seller_name="Card Kingdom", seller_url="https://ck.test/o/2", order_date=None)
    _open(page)
    link = page.locator(".phead .stats a.src")
    expect(link).to_have_text("Open on Card Kingdom")
    expect(link).to_have_attribute("target", "_blank")
    expect(page.locator(".phead .stats")).to_contain_text(re.compile("Added (May 31|Jun 1)"))
    expect(page.locator("body")).not_to_contain_text("View on seller")
    server.order.update(seller_url=None)
    page.reload()
    expect(page.locator(".phead .stats a")).to_have_count(0)
    expect(page.locator(".phead .stats")).not_to_contain_text("Card Kingdom")


def test_order_detail_names_a_double_faced_card_by_layout_and_overdue_wins(page, server):
    server.order.update(shipping_status="not_confirmed", estimated_delivery="2026-06-01", tracking_url=None)
    server.cards = [
        _copy(11, "Delver of Secrets // Insectile Aberration", layout="transform", type_line="Creature — Human Wizard // Creature — Human Insect"),
        _copy(12, "Fire // Ice", layout="split", type_line="Instant // Instant")]
    _open(page)
    expect(page.locator("#receipt .ostatus")).to_have_text(re.compile("^Overdue\\s*expected Jun 1$"))
    expect(page.locator(".ctable .trow .nm")).to_have_text(["Delver of Secrets", "FireIce"])  # a split card keeps both faces
    expect(_line(page, "Delver").locator(".dfc")).to_have_count(1)
    expect(_line(page, "Delver").locator(".c-type")).not_to_contain_text("Insect")
    expect(_line(page, "Fire").locator(".dfc")).to_have_count(0)


def test_order_detail_canceled_with_some_arrived_and_a_merged_row_on_a_phone(page, server):
    server.order.update(shipping_status="canceled")
    server.cards = [_copy(11, "Lightning Bolt", printing_id="p", status="owned", purchase_price=0.05),
                    _copy(12, "Lightning Bolt", printing_id="p", status="owned", purchase_price=0.05),
                    _copy(13, "Shock", status="ordered")]
    page.set_viewport_size({"width": 390, "height": 800})
    _open(page)
    expect(page.locator("#receipt .ostatus")).to_have_text("2 of 3 arrived · canceled")
    expect(_line(page, "Lightning Bolt").locator(".o-each")).to_have_text("2 ×")
    expect(_line(page, "Lightning Bolt").locator(".thumb .q")).to_have_count(0)
