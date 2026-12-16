"""Every page's empty state is one component: rules in shared.css, markup from
`emptyState()` in shared.js.

Pages are served through the real page handler, as `test_page_header.py` does;
the helper runs in Chromium, as `test_sets_page.py` runs shared.js.
"""

import re

import pytest
from playwright.sync_api import sync_playwright

from tests.test_page_header import PATHS, STATIC, _get, server  # noqa: F401

#: A selector naming the class: `.empty-state`, its descendants and its action.
RULE = re.compile(r"\.empty-state")


def _without_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


@pytest.mark.parametrize("path", PATHS)
def test_no_routed_page_defines_an_empty_state_rule(server, path):  # noqa: F811
    status, html = _get(server, path)
    assert status == 200
    styles = "".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))
    assert not RULE.search(_without_comments(styles)), f"{path}: page-local .empty-state rule"


def test_only_shared_css_defines_an_empty_state_rule():
    defining = sorted(
        css.name for css in STATIC.rglob("*.css") if RULE.search(_without_comments(css.read_text()))
    )
    assert defining == ["shared.css"]


def test_only_the_helper_writes_the_empty_state_markup():
    hand_written = sorted(
        f.name
        for f in [*STATIC.glob("*.html"), *STATIC.glob("*.js")]
        if f.name != "shared.js" and re.search(r"""class(Name)?\s*=\s*["'`]empty-state""", f.read_text())
    )
    assert hand_written == []


@pytest.mark.parametrize("path", PATHS)
def test_a_page_that_renders_an_empty_state_has_the_helper_and_the_rules(server, path):  # noqa: F811
    _, html = _get(server, path)
    scripts = [html]
    for src in re.findall(r'<script src="(/static/[^"]+)"', html):
        if "/vendor/" not in src and "/static/shared." not in src:
            scripts.append(_get(server, src)[1])
    if not any("emptyState(" in s for s in scripts):
        return
    assert re.search(r'<script src="/static/shared(\.[0-9a-f]+)?\.js"', html), f"{path}: no shared.js"
    assert re.search(r'href="/static/shared(\.[0-9a-f]+)?\.css"', html), f"{path}: no shared.css"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        chromium = pw.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture(scope="module")
def helper_page(browser):
    page = browser.new_page()
    page.set_content("<div id='out'></div>")
    page.add_script_tag(path=str(STATIC / "shared.js"))
    yield page
    page.close()


def _render(page, *args):
    return page.evaluate(
        """args => {
            const out = document.getElementById('out');
            out.innerHTML = emptyState(...args);
            const root = out.firstElementChild;
            return {
                roots: out.children.length,
                cls: root.className,
                parts: [...root.children].map(e => ({
                    tag: e.tagName, text: e.textContent, cls: e.className,
                    href: e.getAttribute('href'), onclick: e.getAttribute('onclick'),
                })),
            };
        }""",
        list(args),
    )


def test_the_helper_renders_the_sentence_then_a_linked_action(helper_page):
    got = _render(helper_page, "No orders yet.", {"label": "Import an order", "href": "/ingestor-order"})
    assert (got["roots"], got["cls"]) == (1, "empty-state")
    assert got["parts"] == [
        {"tag": "P", "text": "No orders yet.", "cls": "", "href": None, "onclick": None},
        {"tag": "A", "text": "Import an order", "cls": "empty-state-action",
         "href": "/ingestor-order", "onclick": None},
    ]


def test_the_helper_renders_a_button_action(helper_page):
    got = _render(helper_page, "No decks yet.", {"label": "New Deck", "onclick": 'open("deck")'})
    assert got["parts"][1] == {
        "tag": "BUTTON", "text": "New Deck", "cls": "empty-state-action",
        "href": None, "onclick": 'open("deck")',
    }


def test_the_helper_escapes_what_it_is_given(helper_page):
    got = _render(helper_page, "No <b>sets</b> yet.")
    assert got["parts"] == [
        {"tag": "P", "text": "No <b>sets</b> yet.", "cls": "", "href": None, "onclick": None}
    ]


@pytest.fixture
def browser_page(browser, server):  # noqa: F811
    """A page on the real server, which holds an empty collection; a script error fails the test."""
    context = browser.new_context(base_url="http://%s:%d" % server.server_address)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    yield page
    context.close()
    assert errors == []


def _act(page, sentence):
    state = page.locator(".empty-state", has_text=sentence)
    state.locator(".empty-state-action").click()


@pytest.mark.parametrize("path, sentence, opened", [
    ("/binders", "No binders yet.", "#binder-modal.active"),
    ("/boxes", "No boxes yet.", "#box-modal.active"),
    ("/decks", "No decks yet.", "#deck-modal.active"),
    ("/sealed", "No sealed products yet.", "#add-search-input"),
])
def test_the_action_opens_what_fills_the_page(browser_page, path, sentence, opened):
    browser_page.goto(path)
    _act(browser_page, sentence)
    browser_page.wait_for_selector(opened)


def test_the_set_value_action_focuses_the_set_search(browser_page):
    browser_page.goto("/set-value")
    _act(browser_page, "No analysis yet.")
    assert browser_page.evaluate("document.activeElement.id") == "set-search"


def test_clearing_a_collection_search_drops_the_query(browser_page):
    browser_page.goto("/collection?q=zzzz")
    _act(browser_page, "No matching cards yet.")
    browser_page.wait_for_selector(".empty-state:has-text('No cards yet.')")
    assert browser_page.input_value("#search-input") == ""


def test_a_filtered_order_list_offers_every_order_back(browser_page):
    order = {"id": 1, "seller_name": "S", "ordered_count": 0, "card_count": 1}
    browser_page.route("**/api/orders", lambda route: route.fulfill(json=[order]))
    browser_page.goto("/orders")
    browser_page.click("#status-filter .pill[data-status=pending]")
    _act(browser_page, "No pending orders yet.")
    browser_page.wait_for_selector(".order-grid")


def test_a_filtered_batch_list_offers_every_batch_back(browser_page):
    batch = {"id": 1, "batch_type": "corner", "card_count": 1}
    browser_page.route(
        "**/api/batches*",
        lambda route: route.fulfill(json=[] if "type=" in route.request.url else [batch]),
    )
    browser_page.goto("/batches")
    browser_page.click("#type-filter .pill[data-type=ocr]")
    _act(browser_page, "No OCR batches yet.")
    browser_page.wait_for_selector(".batch-card")


def test_a_filtered_deck_list_offers_every_deck_back(browser_page):
    deck = browser_page.request.post("/api/decks", data={"name": "Only deck"})
    assert deck.ok
    try:
        browser_page.goto("/decks")
        browser_page.select_option("#status-filter", "ready")
        _act(browser_page, "No ready decks yet.")
        browser_page.wait_for_selector("text=Only deck")
    finally:
        browser_page.request.delete(f"/api/decks/{deck.json()['id']}")


def test_an_empty_deck_offers_to_add_a_card(browser_page):
    deck = browser_page.request.post("/api/decks", data={"name": "Empty deck"})
    assert deck.ok
    try:
        browser_page.goto(f"/decks/{deck.json()['id']}")
        browser_page.locator(".empty-state-action").filter(visible=True).click()
        browser_page.wait_for_selector("#add-cards-modal.active")
    finally:
        browser_page.request.delete(f"/api/decks/{deck.json()['id']}")


def test_an_empty_binder_offers_to_add_a_card(browser_page):
    binder = browser_page.request.post("/api/binders", data={"name": "Empty binder"})
    assert binder.ok
    try:
        browser_page.goto(f"/binders/{binder.json()['id']}")
        _act(browser_page, "No cards in this binder yet.")
        browser_page.wait_for_selector("#add-cards-modal.active")
    finally:
        browser_page.request.delete(f"/api/binders/{binder.json()['id']}")


def test_clearing_set_filters_drops_them_from_the_address(browser_page):
    body = {"rows": [], "set": {"set_code": "fdn", "set_name": "Foundations"}, "sections": {}}
    browser_page.route("**/api/set-browse/**", lambda route: route.fulfill(json=body))
    browser_page.goto("/sets/fdn?q=zzzz")
    with browser_page.expect_request(lambda r: "/api/set-browse/" in r.url and "q=zzzz" not in r.url):
        _act(browser_page, "No matching printings yet.")
    assert "q=" not in browser_page.url
    assert browser_page.input_value("#q") == ""


def test_an_order_with_no_cards_offers_to_add_one(browser_page):
    browser_page.route("**/api/orders/1", lambda route: route.fulfill(json={"id": 1, "seller_name": "S"}))
    browser_page.route("**/api/orders/1/cards", lambda route: route.fulfill(json=[]))
    browser_page.goto("/orders/1")
    _act(browser_page, "No cards in this order yet.")
    browser_page.wait_for_selector("#search-overlay.active")


def test_clearing_the_set_name_filter_brings_the_sets_back(browser_page):
    fdn = {
        "set_code": "fdn", "set_name": "Foundations", "set_type": "core", "released_at": "2024-11-15",
        "owned_total": 1, "total_total": 2, "owned_base": None, "total_base": None,
    }
    browser_page.route("**/api/sets/index", lambda route: route.fulfill(json=[fdn]))
    browser_page.goto("/sets")
    browser_page.fill("#set-filter", "zzzz")
    _act(browser_page, "No matching sets yet.")
    assert browser_page.input_value("#set-filter") == ""
    browser_page.wait_for_selector("#sets-no-match", state="hidden")


def test_the_empty_cube_list_offers_a_new_cube(browser_page):
    browser_page.goto("/cubes")
    _act(browser_page, "No cubes yet.")
    browser_page.wait_for_selector("#new-cube-name, #nc-name")


def test_an_empty_cube_points_at_its_card_input(browser_page):
    cube = browser_page.request.post("/api/cubes", data={"name": "Empty cube"})
    assert cube.ok
    cube_id = cube.json()["id"]
    try:
        browser_page.goto(f"/cubes/{cube_id}")
        _act(browser_page, "No cards yet.")
        assert browser_page.evaluate("document.activeElement.id") == "add-card"
    finally:
        browser_page.request.delete(f"/api/cubes/{cube_id}?packs=detach")


def test_clearing_sealed_filters_brings_the_products_back(browser_page):
    entry = {"id": 1, "sealed_product_uuid": "u1", "name": "Play Box", "set_name": "Foundations",
             "set_code": "fdn", "category": "booster_box", "status": "owned", "quantity": 1}
    browser_page.route("**/api/sealed/collection", lambda route: route.fulfill(json=[entry]))
    browser_page.goto("/sealed")
    browser_page.fill("#search-input", "zzzz")
    _act(browser_page, "No matching sealed products yet.")
    assert browser_page.input_value("#search-input") == ""
    browser_page.wait_for_selector("#main >> text=Foundations")


def test_the_booster_sheet_action_focuses_the_set_search(browser_page):
    browser_page.route(
        "**/api/sets", lambda route: route.fulfill(json=[{"code": "fdn", "name": "Foundations"}])
    )
    browser_page.goto("/sheets")
    browser_page.wait_for_selector("#set-input:enabled")
    browser_page.evaluate("document.activeElement.blur()")
    _act(browser_page, "No booster sheets yet.")
    assert browser_page.evaluate("document.activeElement.id") == "set-input"


def test_an_empty_box_offers_to_add_a_card(browser_page):
    box = browser_page.request.post("/api/boxes", data={"name": "Empty box"})
    assert box.ok
    try:
        browser_page.goto(f"/boxes/{box.json()['id']}")
        _act(browser_page, "No cards in this box yet.")
        browser_page.wait_for_selector("#add-cards-modal.active")
    finally:
        browser_page.request.delete(f"/api/boxes/{box.json()['id']}")


# ── design tokens and theme ─────────────────────────────────────────────────

DARK_BG, LIGHT_BG = "#0f1012", "#f7f7f8"
DARK_INK, LIGHT_INK = "#0f1012", "#ffffff"
INK = {DARK_BG: DARK_INK, LIGHT_BG: LIGHT_INK}


@pytest.mark.parametrize("path, kind", [
    ("/static/tokens.html", "Tokens"),
    ("/static/tokens.css", "--accent-ink"),
    ("/static/theme.js", "dd-theme"),
    ("/static/inventory/census.json", '"kinds"'),
])
def test_the_design_system_is_served(server, path, kind):  # noqa: F811
    status, body = _get(server, path)
    assert status == 200
    assert kind in body


def _variable(page, name, selector="html"):
    return page.evaluate(
        "([s, n]) => getComputedStyle(document.querySelector(s)).getPropertyValue(n).trim()", [selector, name],
    )


@pytest.fixture
def themed(browser, server):  # noqa: F811
    """Open the tokens page on a device of one colour scheme, with a stored choice or none."""
    contexts = []
    errors = []

    def open_page(scheme, choice=None, width=1440, init_script=None):
        context = browser.new_context(
            base_url="http://%s:%d" % server.server_address,
            color_scheme=scheme, viewport={"width": width, "height": 812},
        )
        contexts.append(context)
        if choice:
            context.add_init_script(f"localStorage.setItem('dd-theme', '{choice}')")
        if init_script:
            context.add_init_script(init_script)
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("/static/tokens.html")
        page.wait_for_selector("#sizemap tbody tr")  # the census has been read and drawn
        return page

    yield open_page
    for context in contexts:
        context.close()
    assert errors == []


@pytest.mark.parametrize("scheme, choice, bg", [
    ("light", None, DARK_BG),
    ("dark", "light", LIGHT_BG),
    ("light", "dark", DARK_BG),
    ("light", "system", LIGHT_BG),
    ("dark", "system", DARK_BG),
])
def test_the_stored_choice_picks_the_theme(themed, scheme, choice, bg):
    page = themed(scheme, choice)
    assert _variable(page, "--bg") == bg
    assert _variable(page, "--accent-ink") == INK[bg]
    assert page.evaluate("ddTheme.get()") == (choice or "dark")


def test_the_stored_choice_is_applied_before_there_is_anything_to_paint(themed):
    page = themed("dark", "light", init_script="""
        new MutationObserver((_, observer) => {
            if (!document.body) return;
            window.themeAtBody = document.documentElement.dataset.theme || "dark";
            observer.disconnect();
        }).observe(document, { childList: true, subtree: true });
    """)
    assert page.evaluate("window.themeAtBody") == "light"


def test_system_follows_the_device_while_the_page_is_open(themed):
    page = themed("dark", "system")
    page.emulate_media(color_scheme="light")
    page.wait_for_function("document.documentElement.dataset.theme === 'light'")
    assert _variable(page, "--bg") == LIGHT_BG
    page.emulate_media(color_scheme="dark")
    page.wait_for_function("!document.documentElement.dataset.theme")
    assert _variable(page, "--bg") == DARK_BG


def test_setting_a_choice_keeps_it_and_applies_it(themed):
    page = themed("dark")
    page.evaluate("ddTheme.set('light')")
    assert page.evaluate("localStorage.getItem('dd-theme')") == "light"
    assert _variable(page, "--bg") == LIGHT_BG


@pytest.mark.parametrize("choice", ["dark", "light"])
def test_the_tokens_page_shows_both_themes_whatever_is_chosen(themed, choice):
    page = themed("dark", choice)
    for pane, bg in [("dark", DARK_BG), ("light", LIGHT_BG)]:
        assert _variable(page, "--bg", f".pane[data-theme={pane}]") == bg
        assert _variable(page, "--accent-ink", f".pane[data-theme={pane}]") == INK[bg]
    assert _variable(page, "--rarity-common", ".pane[data-theme=light]") == "#5f626b"
    assert _variable(page, "--rarity-common", ".pane[data-theme=dark]") == "#9a9ca3"


def test_the_tokens_page_does_not_scroll_sideways_on_a_phone(themed):
    page = themed("dark", width=390)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
