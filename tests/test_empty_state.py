"""Every page's empty state is one component: rules in shared.css, markup from
`emptyState()` in shared.js.

Pages are served through the real page handler, as `test_page_header.py` does;
the helper runs in Chromium, as `test_sets_page.py` runs shared.js.
"""

import re

import pytest
from playwright.sync_api import sync_playwright

from tests.test_page_header import PATHS, STATIC, _get, server  # noqa: F401
from tests.viewport import resize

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


def _add_to_an_empty_container(page, kind):
    """The binder and box pages are built from the shared parts, whose empty state is `.empty`."""
    state = page.locator(".empty", has_text=f"No cards in this {kind} yet.")
    state.get_by_role("button", name="Add cards").click()
    page.wait_for_selector("#add-cards-form")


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
    """Collection is built from the design parts, whose empty state is components.css's."""
    browser_page.goto("/collection?q=zzzz")
    browser_page.locator(".empty", has_text="No cards match").get_by_role("button", name="Clear search").click()
    browser_page.wait_for_selector(".empty:has-text('No cards yet.')")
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
        browser_page.locator("#cards .empty [data-add]").click()
        browser_page.wait_for_selector(".sheet #picker-search")
    finally:
        browser_page.request.delete(f"/api/decks/{deck.json()['id']}")


def test_an_empty_binder_offers_to_add_a_card(browser_page):
    binder = browser_page.request.post("/api/binders", data={"name": "Empty binder"})
    assert binder.ok
    try:
        browser_page.goto(f"/binders/{binder.json()['id']}")
        _add_to_an_empty_container(browser_page, "binder")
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
    browser_page.locator(".empty", has_text="No cards on this order yet.").locator("button").click()
    browser_page.wait_for_selector(".sheet [name=q]")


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
        browser_page.locator("#cards .empty [data-add]").click()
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
    browser_page.locator(".empty", has_text="No booster sheets yet.").locator("button").click()
    assert browser_page.evaluate("document.activeElement.id") == "set-input"


def test_an_empty_box_offers_to_add_a_card(browser_page):
    box = browser_page.request.post("/api/boxes", data={"name": "Empty box"})
    assert box.ok
    try:
        browser_page.goto(f"/boxes/{box.json()['id']}")
        _add_to_an_empty_container(browser_page, "box")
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


# ── shared page parts ───────────────────────────────────────────────────────

NAV = [
    ("Collection", "/collection"), ("Decks", "/decks"), ("Cubes", "/cubes"), ("Binders", "/binders"),
    ("Boxes", "/boxes"), ("Sealed", "/sealed"), ("Orders", "/orders"), ("Sets", "/sets"), ("Add cards", "/upload"),
]
#: Each part the gallery shows, by its section, and what has to be visible in it.
PARTS = {
    "site-header": ".site .brand", "page-header": ".phead h1", "toolbar": ".toolbar .search",
    "buttons": ".btn-danger", "fields": ".field", "segmented": ".seg", "badges": ".badge-ok",
    "stats": ".stat", "card-frame": ".frame", "menu": ".menu-list", "sheet": ".sheet",
    "review": ".review", "checks": ".check", "empty": ".empty", "toast": ".toast",
    "breadcrumb": ".crumb", "stepper": ".stepper", "progress": ".progress", "tabs": ".tabs", "chips": ".chip",
    "card-sheet": "[data-open-card]", "card-list": ".colcards .crow", "card-table": ".ctable .trow",
    "cards-a-row": ".gridsize .stepper", "binder-tile": ".bt .pip",
}
PHONE = {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True}


def test_the_gallery_needs_no_stylesheet_but_the_tokens_the_components_and_the_vendored_fonts(server):  # noqa: F811
    status, html = _get(server, "/static/components.html")
    assert status == 200
    sheets = re.findall(r'<link rel="stylesheet" href="([^"]+)"', html)
    assert sorted(re.sub(r"\.[0-9a-f]{16}(?=\.css$)", "", s) for s in sheets) == [
        "/static/components.css", "/static/tokens.css",
        "/static/vendor/keyrune/keyrune.min.css", "/static/vendor/mana-font/mana.min.css",
    ]


@pytest.fixture
def gallery(browser, server):  # noqa: F811
    """Open the parts gallery in a context of the caller's shape; a script error fails the test."""
    contexts, errors = [], []

    def open_page(clock=False, **options):
        options.setdefault("viewport", {"width": 1280, "height": 812})
        context = browser.new_context(base_url="http://%s:%d" % server.server_address, **options)
        contexts.append(context)
        context.route("https://cards.scryfall.io/**", lambda route: route.abort())
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        if clock:
            page.clock.install()
        page.goto("/static/components.html")
        page.wait_for_selector("[data-part=review] .review")  # the sample cards have been read and drawn
        return page

    yield open_page
    for context in contexts:
        context.close()
    assert errors == []


def _background(page):
    return page.evaluate("getComputedStyle(document.body).backgroundColor")


def test_the_gallery_shows_every_part_in_both_themes(gallery):
    page = gallery()
    dark = _background(page)
    for theme in ["Dark", "Light"]:
        page.click(f".g-head button:text-is('{theme}')")
        for part, selector in PARTS.items():
            assert page.locator(f"[data-part={part}] {selector}").first.is_visible(), (theme, part)
    assert _background(page) != dark


def test_the_gallery_fits_a_phone_and_hovers_only_where_a_pointer_can(gallery):
    page = gallery(**PHONE)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    stray = page.evaluate("""() => {
        const stray = [];
        const walk = (rules, hover) => {
            for (const rule of rules) {
                const here = hover || (rule.media && /\\(hover:\\s*hover\\)/.test(rule.media.mediaText));
                if (!here && /:hover/.test(rule.selectorText || '')) stray.push(rule.selectorText);
                if (rule.cssRules) walk(rule.cssRules, here);
            }
        };
        walk([...document.styleSheets].find(s => /components(\\.\\w+)?\\.css/.test(s.href)).cssRules, false);
        return stray;
    }""")
    assert stray == []


@pytest.mark.parametrize("shape, peeks", [({}, 1), (PHONE, 0)], ids=["mouse", "touch"])
def test_a_card_is_peeked_at_only_by_a_pointer_that_hovers(gallery, shape, peeks):
    page = gallery(**shape)
    for card in ["[data-part=card-frame] figure", "[data-part=review] .cand"]:
        page.locator(card).nth(1).hover()
        assert page.locator(".peek").count() == peeks, card
        page.mouse.move(0, 0)


def test_the_review_item_answers_its_keys(gallery):
    page = gallery()
    rows = page.locator("[data-part=review] .cand")
    rows.nth(0).focus()
    page.keyboard.press("2")
    assert rows.nth(1).get_attribute("aria-checked") == "true"
    rows.nth(2).focus()
    page.keyboard.press("Space")
    assert rows.nth(2).get_attribute("aria-checked") == "true"
    page.keyboard.press("Enter")
    assert "confirmed" in page.locator(".toast-host").inner_text()
    page.keyboard.press("s")
    assert "skipped" in page.locator(".toast-host").inner_text()


def _links(locator):
    return [(a.inner_text(), a.get_attribute("href")) for a in locator.all()]


@pytest.mark.parametrize("width", [390, 1024, 1280])
def test_the_site_header_is_one_52px_line(gallery, width):
    page = gallery(viewport={"width": width, "height": 812})
    header = page.locator("[data-part=site-header] .site")
    assert header.bounding_box()["height"] == 52
    assert header.locator(".brand").get_attribute("href") == "/"
    assert header.get_by_role("link", name="Search").get_attribute("href") == "/collection"


def test_at_1024_every_nav_link_shows_whole(gallery):
    page = gallery(viewport={"width": 1024, "height": 812})
    nav = page.locator("[data-part=site-header] .site nav")
    assert _links(nav.locator("a")) == NAV
    assert nav.locator("a[aria-current=page]").inner_text() == "Cubes"
    assert nav.evaluate("""n => [...n.querySelectorAll('a')].every(a => {
        const r = a.getBoundingClientRect(), box = n.getBoundingClientRect();
        return r.width > 0 && r.left >= box.left && r.right <= box.right && r.right <= innerWidth;
    }) && n.scrollWidth <= n.clientWidth""")


def test_on_a_phone_the_nav_is_in_the_menu_sheet(gallery):
    page = gallery(**PHONE)
    header = page.locator("[data-part=site-header] .site")
    assert not header.locator("nav").is_visible()
    header.get_by_role("button", name="Menu").tap()
    assert _links(page.locator(".scrim:not(.inline-sheet) .sheet a")) == NAV
    page.locator(".scrim:not(.inline-sheet) .sheet").get_by_role("menuitem", name="Decks").tap()
    page.wait_for_url("**/decks")


def test_a_theme_chosen_in_settings_survives_a_reload(gallery):
    page = gallery()
    dark = _background(page)
    page.locator("[data-part=site-header] .site").get_by_role("button", name="Settings").click()
    page.locator(".scrim:not(.inline-sheet) .sheet").get_by_role("button", name="Light").click()
    light = _background(page)
    assert light != dark
    page.reload()
    page.wait_for_selector("[data-part=review] .review")
    assert _background(page) == light


def test_on_a_phone_the_page_header_keeps_every_action_in_its_menu(gallery):
    page = gallery(**PHONE)
    page.evaluate("""DD.pageHeader(document.querySelector('[data-part=page-header] .stage'), {
        title: 'T', actions: [{label: 'Receive all', primary: true, onSelect: () => { window.received = true }}, {label: 'Edit'}],
        more: [{label: 'Rename'}, '-', {label: 'Delete', danger: true}]})""")
    head = page.locator("[data-part=page-header] .phead")
    assert [b.inner_text() for b in head.locator(".btn").all() if b.is_visible()] == ["\u22ef"]
    head.get_by_role("button", name="More").tap()
    assert page.locator(".scrim:not(.inline-sheet) [role=menuitem]").all_inner_texts() == [
        "Receive all", "Edit", "Rename", "Delete",
    ]
    page.locator(".scrim:not(.inline-sheet)").get_by_role("menuitem", name="Receive all").tap()
    assert page.evaluate("window.received")


def test_with_a_mouse_the_page_header_menu_holds_only_the_rest(gallery):
    page = gallery()
    head = page.locator("[data-part=page-header] .phead")
    assert head.get_by_role("button", name="Edit").is_visible()
    head.get_by_role("button", name="More").click()
    assert "Edit" not in page.locator(".popover [role=menuitem]").all_inner_texts()


def test_the_toolbar_is_search_group_and_three_views(gallery):
    bar = gallery().locator("[data-part=toolbar] .toolbar")
    assert bar.locator(":scope > *").evaluate_all("els => els.map(e => e.classList[0])") == ["search", "select", "seg"]
    assert bar.locator(".select option:checked").text_content() == "Group: Type"
    assert bar.locator(".seg button").evaluate_all("els => els.map(e => e.ariaLabel)") == ["Compact", "Grid", "List"]


def test_on_a_phone_the_toolbar_leaves_the_group_select_out(gallery):
    assert not gallery(**PHONE).locator("[data-part=toolbar] .select").is_visible()


def test_on_a_phone_chips_and_a_long_title_wrap(gallery):
    page = gallery(**PHONE)
    row = page.locator("[data-part=chips].chips")
    assert row.evaluate("e => e.scrollWidth <= e.clientWidth")
    title = page.locator("[data-part=page-header] .phead h1")
    title.evaluate("e => e.textContent = 'Innistrad Remastered Set Cube With A Very Long Name'")
    assert title.evaluate("e => e.scrollWidth <= e.clientWidth && e.offsetHeight > 1.5 * parseFloat(getComputedStyle(e).lineHeight)")


@pytest.mark.parametrize("shape, opened, absent", [
    ({}, ".popover", ".scrim:not(.inline-sheet)"),
    (PHONE, ".scrim:not(.inline-sheet) .sheet", ".popover"),
], ids=["popover", "sheet"])
def test_a_menu_closes_on_escape_or_outside_and_gives_focus_back(gallery, shape, opened, absent):
    page = gallery(**shape)
    more = page.locator("[data-part=page-header] [aria-label=More]")
    for dismiss in [lambda: page.keyboard.press("Escape"), lambda: page.mouse.click(5, 5)]:
        more.click()
        assert page.locator(f"{opened} [role=menuitem]").first.is_visible()
        assert page.locator(absent).count() == 0
        dismiss()
        assert page.locator(opened).count() == 0
        assert more.evaluate("e => e === document.activeElement")


@pytest.mark.parametrize("shape, height", [({}, 36), (PHONE, 44)], ids=["mouse", "touch"])
def test_a_button_is_as_tall_as_its_pointer_needs(gallery, shape, height):
    page = gallery(**shape)
    for button in page.locator("[data-part=buttons] .btn").all():
        assert button.bounding_box()["height"] == height


def test_the_progress_bar_holds_no_text(gallery):
    bars = gallery().locator("[data-part=progress] .progress .bar")
    assert bars.count() > 0
    assert [t.strip() for t in bars.all_text_contents()] == [""] * bars.count()


def test_a_toast_shows_one_message_offers_undo_and_leaves(gallery):
    page = gallery(clock=True)
    page.evaluate("DD.toast('First')")
    page.evaluate("DD.toast('Second', {undo: () => { window.undone = true }})")
    host = page.locator(".toast-host .toast")
    assert host.count() == 1 and "Second" in host.inner_text()
    host.get_by_role("button", name="Undo").click()
    assert page.evaluate("window.undone") and host.count() == 0
    page.evaluate("DD.toast('Third')")
    page.clock.run_for(10_000)
    assert host.count() == 0


def test_a_stepper_stops_at_its_ends(gallery):
    page = gallery()
    page.evaluate("""DD.stepper(document.querySelector('[data-part=stepper] .stage'),
        {value: 1, min: 1, max: 2, onChange: v => { window.stepped = v }})""")
    fewer = page.locator("[data-part=stepper] [aria-label='One fewer']")
    more = page.locator("[data-part=stepper] [aria-label='One more']")
    assert fewer.is_disabled()
    more.click()
    assert page.evaluate("window.stepped") == 2 and more.is_disabled() and fewer.is_enabled()


# ── shared card parts ───────────────────────────────────────────────────────

LIST = "[data-part=card-list]"


def _view(page, name):
    page.click(f"{LIST} .seg button[aria-label={name}]")


@pytest.mark.parametrize("view, entry", [("Compact", ".crow[data-i='0']"), ("List", ".trow[data-i='0'] .nm"), ("Grid", ".tile[data-i='0']")])
def test_a_card_tapped_in_any_view_opens_the_same_sheet(gallery, view, entry):
    page = gallery()
    _view(page, view)
    page.click(f"{LIST} {entry}")
    sheet = page.locator(".cardsheet")
    for part in [
        ".side .frame img", ".oracle .rules", ".oracle .flavor", ".side .cap .pset", "[data-act=buy]",
        "[data-act=sell]", ".copyrow .where", ".pricebox svg", "[data-extra]",
    ]:
        assert sheet.locator(part).first.is_visible(), part
    assert sheet.locator(".copyrow").count() == 2
    assert sheet.locator(".copyrow .where").first.inner_text().split() != []


#: A card nothing is known about beyond its printing, and what a page hands the sheet for it.
OPEN_SHEET = """([copies, extras]) => {
    const card = {name: 'Plain Card', type_line: 'Creature — Zombie', mana_cost: '{B}', cmc: 1, set: 'ISD',
        set_code: 'isd', set_name: 'Innistrad', cn: '85', rarity: 'common', image_uri: '', tcg: 1.5, ck: 1,
        oracle_text: 'First strike', artist: 'A', finishes: ['nonfoil']};
    window.acts = [];
    window.copies = copies;
    window.handle = DD.card.sheet.open(card,
        {copies: () => window.copies, act: (name, what) => window.acts.push([name, what.card.name]), ...extras});
}"""
#: A copy as /api/collection/copies describes what it may become.
LISTED = {
    "id": 7, "finish": "nonfoil", "cond": "NM", "status": "listed", "where": {"kind": "binder", "name": "Trades"},
    "allowed_statuses": ["owned", "sold"], "status_allows_delete": False,
}
OWNED = {
    **LISTED, "id": 8, "status": "owned", "status_allows_delete": True,
    "allowed_statuses": ["listed", "sold", "traded", "gifted", "lost", "removed", "ordered"],
}


def test_the_sheet_offers_no_sell_without_an_owned_copy_and_opens_without_flavour_or_history(gallery):
    page = gallery()
    page.evaluate(OPEN_SHEET, [[LISTED], {}])
    sheet = page.locator(".cardsheet")
    assert sheet.locator("[data-act=buy]").is_visible()
    assert sheet.locator("[data-act=sell]").count() == 0
    assert sheet.locator(".flavor, .pricebox").count() == 0
    assert sheet.locator(".oracle .rules").inner_text() == "First strike"
    assert "Trades" in sheet.locator(".copyrow .where").inner_text()


def test_the_sheet_links_to_the_search_and_the_card_page_and_reports_what_is_chosen(gallery):
    page = gallery()
    page.evaluate(OPEN_SHEET, [[OWNED], {}])
    sheet = page.locator(".cardsheet")
    assert sheet.locator(".ctitle a").first.get_attribute("href") == "/collection?q=%22Plain%20Card%22"
    assert page.locator(".sheet a.btn-primary").get_attribute("href") == "/card/isd/85"
    sheet.locator("[data-act=sell]").click()
    page.click("[role=menuitem]:has-text('Mark listed')")
    sheet.locator(".copyrow").click()
    page.click(".copysheet [data-act=move]")
    page.click("[data-act=cs-back]")
    assert sheet.locator(".side .frame").is_visible()
    assert page.evaluate("window.acts") == [["marklisted", "Plain Card"], ["move", "Plain Card"]]


def test_the_views_and_the_open_sheet_fit_a_phone(gallery):
    page = gallery(**PHONE)
    for view in ["Compact", "List", "Grid"]:
        _view(page, view)
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, view
    page.click(f"{LIST} .tile[data-i='0']")
    assert page.locator(".cardsheet").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert page.eval_on_selector(".cardsheet", "e => e.closest('.sheet').scrollWidth <= e.closest('.sheet').clientWidth")


#: A table of three cards, one with a very long name, grouped, with a column of the page's own.
MOUNT_TABLE = """() => {
    document.body.innerHTML = '<div id="t" style="--ctable-top:0px"></div>';
    const card = (i, name, tcg) => ({i, name, tcg, ck: tcg / 2, qty: 1, owned: true, type_line: 'Creature — Zombie',
        mana_cost: '{B}', cmc: i, set: 'ISD', set_code: 'isd', cn: String(i + 1), rarity: 'common', image_uri: ''});
    const rows = [card(0, 'Bbb', 2), card(1, 'A name so long that it could never fit in any column of any table '.repeat(4), 3), card(2, 'Ccc', 1)];
    const own = {location: {label: 'Location', w: 'minmax(0, 1fr)', under: () => 'In a binder', cell: () => 'In a binder'}};
    DD.ctable.mount(document.getElementById('t'), {cols: DD.ctable.resolve(['qty', 'name', 'type', 'mana', 'location', 'price'], own),
        sort: 'cmc', dir: 'asc', groups: [{id: 'g', name: 'Creatures', n: 3, end: 'two short', rows}]});
}"""


def _names(page):
    return [n[:3] for n in page.locator("#t .trow .nm").all_inner_texts()]


def test_a_table_column_never_moves_and_a_header_sorts_then_reverses(gallery):
    page = gallery()
    page.evaluate(MOUNT_TABLE)
    lefts = page.eval_on_selector_all(
        "#t .chead, #t .trow", "rows => rows.map(r => [...r.children].map(c => Math.round(c.getBoundingClientRect().left)))",
    )
    assert len(lefts) == 4 and all(row == lefts[0] for row in lefts)
    page.click("#t .chead button:has-text('Card')")
    assert _names(page) == ["A n", "Bbb", "Ccc"]
    page.click("#t .chead button:has-text('Card')")
    assert _names(page) == ["Ccc", "Bbb", "A n"]
    heading = page.locator("#t .tgroup")
    assert heading.locator(".num").inner_text() == "3"
    assert heading.locator(".end").inner_text() == "two short"
    assert page.locator("#t .trow .c-location").first.inner_text() == "In a binder"


def test_a_narrow_table_moves_columns_under_the_name_and_a_phone_row_has_one_price(gallery):
    page = gallery(viewport={"width": 800, "height": 812})
    page.evaluate(MOUNT_TABLE)
    row = page.locator("#t .trow").first
    assert row.locator(".under.u-tablet").is_visible() and not row.locator(".c-location").is_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    assert row.locator(".thumb").is_visible() and row.locator(".nm").is_visible()
    assert row.locator(".under.u-phone").is_visible() and row.locator(".under.u-tablet").is_visible()
    assert row.inner_text().count("$") == 1


def _per_row(page):
    return page.eval_on_selector_all(
        f"{LIST} .tile", "tiles => tiles.filter(t => t.offsetTop === tiles[0].offsetTop).length",
    )


def _walk(page, scope, label, stop):
    """Press one end of the control until it disables; the tiles in a row then."""
    button = page.locator(f"{scope} .gridsize button[aria-label='{label}']")
    for _ in range(20):
        if button.is_disabled():
            break
        button.click()
    assert button.is_disabled()
    assert _per_row(page) == stop


def test_cards_a_row_stops_at_its_ends_and_is_kept_for_each_width(gallery):
    page = gallery()
    wide, narrow = f"{LIST} .toolbar", ".sheet"
    _view(page, "Grid")
    assert _per_row(page) == 6
    _walk(page, wide, "More a row", 12)
    _walk(page, wide, "Fewer a row", 1)
    for _ in range(4):
        page.click(f"{wide} button[aria-label='More a row']")

    resize(page, 390, 844)
    assert not page.locator(f"{wide} .gridsize").is_visible()
    assert _per_row(page) == 2
    page.click(f"{LIST} [data-view-menu]")
    _walk(page, narrow, "More a row", 4)
    _walk(page, narrow, "Fewer a row", 1)
    page.click(f"{narrow} button[aria-label='More a row']")
    page.click(f"{narrow} button[aria-label='More a row']")

    page.reload()
    page.wait_for_selector("[data-part=review] .review")
    _view(page, "Grid")
    assert _per_row(page) == 3
    resize(page, 1280, 812)
    assert _per_row(page) == 5


def test_a_tap_on_a_foil_pip_reports_the_card_and_finish_once_and_opens_no_sheet(gallery):
    page = gallery()
    tile = page.locator("[data-part=binder-tile] .bt").first
    name = tile.locator(".art").get_attribute("title")
    tile.locator(".pip.foil").click()
    assert page.locator("[data-part=binder-tile] [data-tapped] li").all_inner_texts() == [f"{name} · foil"]
    assert page.locator(".cardsheet").count() == 0
    tile.locator(".art").click()
    assert page.locator(".cardsheet").is_visible()


def _menu(page):
    return page.locator(".popover [role=menuitem]").all_inner_texts()


def test_a_copy_offers_only_what_its_status_allows(gallery):
    page = gallery()
    page.evaluate(OPEN_SHEET, [[LISTED, OWNED], {}])
    page.click(".copyrow[data-c='7']")
    page.click("[data-act=status]")
    assert _menu(page) == ["Unlist", "Sold"]
    page.keyboard.press("Escape")
    page.click("[data-act=copymore]")
    assert "Delete copy…" not in _menu(page)
    page.keyboard.press("Escape")
    page.click("[data-act=cs-back]")
    page.click(".copyrow[data-c='8']")
    page.click("[data-act=copymore]")
    assert "Delete copy…" in _menu(page)


def test_a_redraw_keeps_the_copy_in_view_and_leaves_one_that_is_gone(gallery):
    page = gallery()
    page.evaluate(OPEN_SHEET, [[LISTED, OWNED], {}])
    page.click(".copyrow[data-c='8']")
    page.evaluate("window.copies.shift(); window.handle.refresh()")
    assert "Copy #8" in page.locator(".copysheet").inner_text()
    page.evaluate("window.copies.length = 0; window.handle.refresh()")
    assert page.locator(".copysheet").count() == 0
    assert page.locator(".cardsheet .none").is_visible()


def test_an_action_from_a_tapped_card_can_redraw_its_sheet(gallery):
    page = gallery()
    page.evaluate("""copy => {
        document.body.innerHTML = '<div id="t"><div data-i="0" tabindex="0">A card</div></div>';
        const card = {name: 'Plain Card', set: 'ISD', set_code: 'isd', cn: '85', rarity: 'common', image_uri: '', type_line: 'Land'};
        const copies = [];
        DD.card.sheet.attach(document.getElementById('t'), () => card,
            {copies: () => copies, act: (name, {sheet}) => { copies.push(copy); sheet.refresh(); }});
    }""", OWNED)
    page.press("#t [data-i]", "Enter")
    page.click(".cardsheet [data-act=add-one]:visible >> nth=0")
    assert page.locator(".cardsheet .copyrow").count() == 1
    page.press(".copyrow", "Enter")
    assert page.locator(".copysheet").is_visible()


def test_a_two_faced_card_flips_and_a_wished_card_offers_to_leave_the_wishlist(gallery):
    page = gallery()
    page.evaluate("""() => {
        const card = {name: 'Front // Back', layout: 'transform', set: 'ISD', set_code: 'isd', cn: '1', rarity: 'rare',
            image_uri: 'https://cards.scryfall.io/normal/front/a.jpg', type_line: 'Creature // Creature',
            oracle_text: '{G/U/P}: Grow\\n//\\n{T}: Howl'};
        window.acts = [];
        DD.card.sheet.open(card, {copies: () => [], act: name => window.acts.push(name),
            wish: () => ({set_code: 'isd', added_at: '2026-01-02', name: 'Front', notes: 'cheap'})});
    }""")
    sheet = page.locator(".cardsheet")
    assert sheet.locator(".rules .ms-gup").count() == 1
    assert "cheap" in sheet.locator(".lists").inner_text()
    page.click("[data-act=wl-remove]")
    page.click("[data-act=flip]")
    assert sheet.locator(".ctitle h2").inner_text() == "Back"
    assert "/back/" in sheet.locator(".side img").get_attribute("src")
    assert sheet.locator(".rules .ms-tap").count() == 1
    assert page.evaluate("window.acts") == ["wl-remove"]


def test_a_price_range_narrows_the_history(gallery):
    page = gallery()
    page.evaluate("""() => {
        const card = {name: 'Old Card', set: 'ISD', set_code: 'isd', cn: '1', rarity: 'rare', image_uri: '', type_line: 'Land'};
        DD.card.sheet.open(card, {copies: () => [], history: () => ({tcgplayer_normal:
            [['2025-01-01', 1], ['2025-06-01', 2], ['2025-11-01', 3], ['2025-12-01', 4]]})});
    }""")
    rows = page.locator(".pricebox tbody tr")
    assert rows.count() == 4
    page.click(".cs-range [data-r='3M']")
    assert rows.count() == 2
    assert page.locator(".cs-range [data-r='3M']").get_attribute("aria-pressed") == "true"


def test_a_card_that_already_shows_its_art_is_not_peeked_at(gallery):
    page = gallery()
    _view(page, "Grid")
    for shown in [f"{LIST} .tile[data-i='0']", "[data-part=binder-tile] .art >> nth=0"]:
        page.hover(shown)
        assert page.locator(".peek").count() == 0, shown
    _view(page, "List")
    page.hover(f"{LIST} .trow[data-i='0'] .nm")
    assert page.locator(".peek").count() == 1


def test_a_menu_of_nothing_but_a_control_takes_arrow_keys(gallery):
    page = gallery()
    page.evaluate("DD.menu(document.querySelector('[data-view-menu]'), DD.card.gridSize(() => {}).menuItems())")
    page.keyboard.press("ArrowDown")
    assert page.locator(".popover .gridsize").is_visible()
