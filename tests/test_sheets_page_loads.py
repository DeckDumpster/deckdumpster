"""The Boosters page (/crack and /sheets): its loading rules, its two tabs, adding and picks.

Tier 1 — no container, no network. The template the route table names runs in a
browser against synthetic `/api/sets`, `/api/products` and `/api/sheets`
payloads, the way `test_sets_page.py` drives the real `/sets` page.

What is pinned here is invisible from either side alone. The bug (de-8ea) was
that `loadProducts()` checked the first product unconditionally and loaded it,
and the deep-link path then re-checked the one the hash asked for — so
`/sheets#set=blb&product=play` fetched `collector` (240 KB, rendered, then
thrown away) before `play`. The server sees two well-formed requests and the
page ends up correct, so neither an API test nor a scenario assertion on the
final DOM can see it. Counting the requests the page issues can.

The same is true of the two rules that follow from it: a superseded load must
not land in the DOM behind the newer one, and a load in flight must not blank
the sheets already on screen. Both are about what the page does *between* two
states, which is why the responses here are delayed from inside the page
rather than served at whatever speed a container happens to manage.
"""

import http.client
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.cli.page_routes import match_page_route
from tests.card_page_answer import card_page
from tests.design_lint import lint
from tests.test_page_header import server  # noqa: F401  (the real handler)

STATIC = Path(cps.__file__).resolve().parent.parent / "static"

# Nothing listens on it — every request is fulfilled from disk or from the
# payloads below. It exists so the page has an origin to resolve `/api/*`
# against, which `about:blank` does not.
PAGE_URL = "https://sheets.test/sheets"

_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}

SETS = [{"code": "blb", "name": "Bloomburrow"}]

# The order matters: `collector` is first, so it is what the old code loaded
# before the hash got a say. Two products with different sheet names is the
# smallest payload that can tell which one reached the DOM.
PRODUCTS = ["collector", "play"]

# Sheet name and card count both differ per product, so the content area and
# the status line each say on their own which product reached the DOM.
SHEETS = {"collector": ("collectorRare", 7), "play": ("playCommon", 9)}


def _narrow(payload, query):
    """Answer as the real route does: `sheet=` that one alone, `cards=0` headers only."""
    sheets = payload["sheets"]
    if "sheet" in query:
        sheets = {query["sheet"][0]: sheets[query["sheet"][0]]}
    if query.get("cards") == ["0"]:
        sheets = {k: {f: v for f, v in s.items() if f != "cards"} for k, s in sheets.items()}
    return {**payload, "sheets": sheets}


def _template(path):
    return STATIC / match_page_route(path).template


def _sheets_payload(product):
    """One sheet, no cards: a folded sheet's header is all the loading tests read."""
    name, card_count = SHEETS[product]
    return {
        "set_code": "blb",
        "product": product,
        "total_weight": 100,
        "variants": [{"index": 0, "weight": 100, "probability": 1.0, "contents": {name: 1}}],
        "sheets": {name: {"foil": False, "total_weight": 100, "card_count": card_count, "cards": []}},
    }


def _fulfill(route, sheets_requests, settings=None):
    url = urlparse(route.request.url)
    path = url.path
    if path == "/api/sets":
        route.fulfill(status=200, content_type="application/json", body=json.dumps(SETS))
        return
    if path == "/api/settings":
        route.fulfill(status=200, content_type="application/json", body=json.dumps({}))
        return
    if path == "/api/products":
        route.fulfill(status=200, content_type="application/json", body=json.dumps(PRODUCTS))
        return
    if path == "/api/sheets":
        query = parse_qs(url.query)
        product = query["product"][0]
        sheets_requests.append(product)
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(_narrow(_sheets_payload(product), query)),
        )
        return
    if path == "/api/prices-status":
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"available": False, "last_modified": None}))
        return
    page_path = path in ("/sheets", "/crack")
    file = _template(path) if page_path else STATIC / path.removeprefix("/static/")
    if (path.startswith("/static/") or page_path) and file.is_file():
        route.fulfill(
            status=200,
            content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"),
            body=file.read_bytes(),
        )
        return
    route.fulfill(status=404, body="")


def _wait_for_sheets(page):
    """A finished load is told by the folded sheets on screen."""
    page.wait_for_selector(".sec[data-sheet]")


def _product(page):
    return page.locator('#products button[aria-pressed="true"]').get_attribute("data-product")


def _one_sheet(page, count):
    page.wait_for_function(
        """n => { const s = document.querySelectorAll('.sec[data-sheet]');
                  return s.length === 1 && s[0].innerText.includes(n + ' cards'); }""", arg=count)


@pytest.fixture(scope="module")
def browser():
    """Chromium from the Playwright the UI tests already depend on — no
    container and no network, so this stays a tier-1 test. Install once with
    `uv run playwright install chromium`."""
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def load_sheets(browser):
    """Drive the real /sheets page and hand back the page, the products it
    asked `/api/sheets` for in order, and anything it threw."""

    pages = []

    def load(hash_part=""):
        page = browser.new_page()
        pages.append(page)
        errors = []
        sheets_requests = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", lambda route: _fulfill(route, sheets_requests))
        page.goto(PAGE_URL + hash_part)
        # No hash means no selection, so there are no sheets to wait for —
        # the set input becoming enabled is where that page is ready.
        if hash_part:
            _wait_for_sheets(page)
        else:
            page.wait_for_selector("#set-input:not([disabled])")
        return page, sheets_requests, errors

    yield load
    for page in pages:
        page.close()


def test_deep_link_fetches_only_the_product_it_names(load_sheets):
    """de-8ea. The old path checked the first product, loaded it, and only then
    let the hash select another — so every deep link to a non-first product
    fetched, parsed and rendered a payload it immediately discarded, and the
    two responses raced for the DOM on the way."""
    page, requests, errors = load_sheets("#set=blb&product=play")

    assert requests == ["play"], f"expected one fetch for `play`, got {requests}"
    assert _product(page) == "play"
    assert "Play Common" in page.inner_text("#main")
    assert errors == []


def test_deep_link_to_an_absent_product_falls_back_to_the_first(load_sheets):
    """A hash naming a product this set does not have still loads the set, once.
    That is what the old re-check did too — it simply found no radio to check —
    so the fallback is preserved behaviour, not new modality."""
    page, requests, errors = load_sheets("#set=blb&product=nonesuch")

    assert requests == ["collector"], f"expected one fetch for `collector`, got {requests}"
    assert _product(page) == "collector"
    assert errors == []


def test_selecting_a_set_by_hand_fetches_one_product(load_sheets):
    """The interactive path shares `loadProducts`, so it is pinned here too:
    picking a set loads the first product's sheets and nothing else."""
    page, requests, errors = load_sheets()

    page.fill("#set-input", "Bloom")
    page.click("#set-dropdown button")
    _wait_for_sheets(page)

    assert requests == ["collector"], f"expected one fetch, got {requests}"
    assert errors == []


# Applied inside the page so the delay is the test's, not the transport's: it
# holds `/api/sheets` for the named product long enough that the assertions
# below are about ordering rather than about how fast a route handler ran.
_DELAY_PRODUCT = """
([product, ms]) => {
  const orig = window.fetch;
  window.fetch = (url, opts) => {
    if (String(url).includes('product=' + product)) {
      return new Promise(resolve => setTimeout(() => resolve(orig(url, opts)), ms));
    }
    return orig(url, opts);
  };
}
"""


def test_a_load_in_flight_does_not_blank_the_sheets_on_screen(load_sheets):
    """The page used to open a load by writing "Loading sheets..." over `content`,
    so switching product flashed an empty page over sheets that were still
    perfectly valid. The replacement is built off-document and swapped in whole."""
    page, requests, errors = load_sheets("#set=blb&product=play")

    before = page.inner_text("#main")
    assert "Play Common" in before

    page.evaluate(_DELAY_PRODUCT, ["collector", 500])
    page.click('[data-product="collector"]')

    assert page.inner_text("#main") == before, "content was blanked before the replacement arrived"

    _one_sheet(page, 7)
    assert "Collector Rare" in page.inner_text("#main")
    assert "Play Common" not in page.inner_text("#main")
    assert errors == []


def test_the_newest_load_wins_even_when_it_answers_first(load_sheets):
    """Two loads really can be in flight — switch product while the first is
    still downloading. Nothing sequences them, so without a supersede the
    slower response renders last and the page shows a product nobody asked
    for. Here the *older* load is the slow one, which is the order that used to
    lose.

    This one held before the fix too — de-ear left a request token behind that
    kept the stale response out of the DOM. The token is gone now, replaced by
    an abort that also stops the transfer, so the rule it guarded is pinned
    here rather than left resting on a comment."""
    page, requests, errors = load_sheets("#set=blb&product=play")

    page.evaluate(_DELAY_PRODUCT, ["collector", 500])
    page.click('[data-product="collector"]')
    page.click('[data-product="play"]')

    # Long enough that the superseded `collector` response has come and gone.
    page.wait_for_timeout(1200)

    assert "Play Common" in page.inner_text("#main")
    assert "Collector Rare" not in page.inner_text("#main")
    _one_sheet(page, 9)
    assert errors == []


@pytest.mark.parametrize("path", ["/sheets", "/crack"])
def test_sheets_route_serves_the_page(path):
    """The tests above drive the template directly, so the route that reaches it in
    the real server is asserted separately."""
    route = match_page_route(path)
    assert route is not None
    assert route.template == "boosters.html"
    assert not route.parametrized


# ── Ownership and adding (Explore sheets and Crack-a-pack), as Set browse does ──

CRACK_URL = "https://sheets.test/crack"


def _card(number, printing_id, owned, **extra):
    return {
        "uuid": f"u{number}", "name": f"Card {number}", "set_code": "blb",
        "collector_number": str(number), "rarity": "common", "printing_id": printing_id,
        "image_uri": f"https://sheets.test/img/{printing_id}.jpg", "weight": 1, "pull_rate": 0.5,
        "foil": False, "border_color": "black", "frame_effects": [], "is_full_art": False,
        "ck_url": "", "tcg_price": None, "ck_price": None, "sheet_name": "playCommon",
        "owned_qty": owned, "owned": [{"finish": "nonfoil", "qty": owned},
                                      {"finish": "foil", "qty": 0}],
        "finishes": '["nonfoil", "foil"]', "type_line": "Creature",
        "mana_cost": "{G}", "cmc": 1, "layout": "normal", "set_name": "Bloomburrow", **extra,
    }


def _copy(copy_id, finish="nonfoil", status="owned"):
    return {"id": copy_id, "finish": finish, "status": status, "condition": "Near Mint", "printing_id": "p-one", "status_history": [],
            "allowed_statuses": ["listed"], "status_allows_delete": True}


def _owned_sheets_payload():
    """`p-one` sits on two sheets: adding it must fill both of its pips."""
    sheet = lambda cards: {"foil": False, "total_weight": len(cards), "card_count": len(cards),
                           "cards": cards}
    return {
        "set_code": "blb", "product": "play", "total_weight": 100,
        "variants": [{"index": 0, "weight": 100, "probability": 1.0,
                      "contents": {"playCommon": 1, "playWildcard": 1}}],
        "sheets": {"playCommon": sheet([_card(1, "p-one", 1), _card(2, "p-two", 0)]),
                   "playWildcard": sheet([_card(1, "p-one", 1)])},
    }


@pytest.fixture
def open_owned(browser):
    """A real page over synthetic booster payloads; `writes` is what it sent."""
    pages = []

    def open_page(url, refuse=None, requests=None, cards=None, sets=None,
                  refuse_sheet=None, priced_at=None, settings=None, held=None, **context):
        context.setdefault("viewport", {"width": 1200, "height": 800})
        page = browser.new_context(**context).new_page()
        pages.append(page)
        writes, errors = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        copies = held if held is not None else [_copy(41), _copy(7)]

        def reply(route, body, status=200):
            route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

        def handle(route):
            request = route.request
            path = urlparse(request.url).path
            if path == "/api/collection":
                writes.append(json.loads(request.post_data))
                if refuse:
                    reply(route, {"error": refuse}, 400)
                else:
                    if writes[-1]["printing_id"] == "p-one" and not any(c["id"] == 90 for c in copies):
                        copies.insert(0, _copy(90, finish=writes[-1]["finish"]))
                    reply(route, {"id": 90, "ids": [90], "batch_id": 7})
            elif path == "/api/collection/copies":
                finish = parse_qs(urlparse(request.url).query).get("finish")
                reply(route, [c for c in copies if not finish or c["finish"] in finish])
            elif path.endswith(("/dispose", "/receive")):
                writes.append((path, json.loads(request.post_data) if request.post_data else None))
                reply(route, {"ok": True})
            elif path == "/api/collection/90":
                copies.clear()
                reply(route, {"ok": True})
            elif path == "/api/card/page":
                shown = {**_card(1, "p-one", 1), "set_code": "blb", "collector_number": "1", "flavor_text": "It grows."}
                reply(route, card_page(shown, copies, oracle_id="o-one", oracle_text="Trample"))
            elif path.startswith("/api/price-history/"):
                reply(route, {"tcgplayer_normal": [{"date": "2026-01-01", "price": 1.0},
                                                   {"date": "2026-02-01", "price": 2.0}]})
            elif path == "/api/wishlist" and request.method == "GET":
                reply(route, [])
            elif path == "/api/wishlist":
                writes.append((path, json.loads(request.post_data)))
                reply(route, {"id": 5})
            elif path in ("/api/collection/41", "/api/collection/7"):
                writes.append(f"{request.method} {path}")
                copies[:] = [c for c in copies if c["id"] != int(path.rsplit("/", 1)[1])]
                reply(route, {"ok": True})
            elif path == "/api/settings" and settings:
                reply(route, settings)
            elif path == "/api/sets" and sets:
                reply(route, sets)
            elif path == "/api/prices-status" and priced_at:
                reply(route, {"available": True, "last_modified": priced_at})
            elif path == "/api/sheets":
                query = parse_qs(urlparse(request.url).query)
                if refuse_sheet and "sheet" in query:
                    reply(route, {"error": refuse_sheet}, 400)
                    return
                if requests is not None:
                    requests.append({k: v[0] for k, v in query.items()})
                reply(route, _narrow(_owned_sheets_payload(), query))
            elif path == "/api/generate":
                asked = json.loads(request.post_data)
                reply(route, {"set_code": asked["set_code"], "seed": asked.get("seed", 2), "variant_index": 0,
                              "variant_weight": 1, "total_weight": 1,
                              "cards": cards or [_card(1, "p-one", 1), _card(2, "p-two", 0)]})
            else:
                _fulfill(route, [])

        page.route("**/*", handle)
        page.goto(url)
        return page, writes, errors

    yield open_page
    for page in pages:
        page.context.close()


def _open_common(open_owned, **kwargs):
    page, writes, errors = open_owned(PAGE_URL + "#set=blb&product=play", **kwargs)
    _wait_for_sheets(page)
    for name in ("playCommon", "playWildcard"):
        page.locator(f'.sec[data-sheet="{name}"] > button').click()
        page.wait_for_selector(f'.sec[data-sheet="{name}"] .bt')
    return page, writes, errors


def _posted(write):
    return write["printing_id"], write["finish"], write["condition"]


def _filled(page, finish):
    """Which tiles, in page order, show `finish` as held."""
    return [tile.locator(f'.pip[data-pip="{finish}"].on').count() == 1
            for tile in page.locator(".bt").all()]


def test_a_sheet_card_shows_what_is_owned_and_a_pip_adds_that_finish(open_owned):
    page, writes, errors = _open_common(open_owned)

    assert _filled(page, "nonfoil") == [True, False, True]
    assert _filled(page, "foil") == [False, False, False]

    with page.expect_response("**/api/collection"):
        page.locator(".bt .pip.foil").first.click()

    assert [_posted(w) for w in writes] == [("p-one", "foil", "Near Mint")]
    assert writes[0]["batch"]["batch_type"] == "binder_click"
    assert _filled(page, "foil") == [True, False, True]
    assert page.locator(".bt:not(:has(.pip.on))").count() == 1
    # A pip is not the card: it must not also open the card sheet.
    assert page.locator(".cardsheet").count() == 0
    assert errors == []


def test_the_condition_chosen_on_the_page_is_what_every_add_posts(open_owned):
    page, writes, errors = _open_common(open_owned)

    page.click('[data-tab="open"]')
    page.select_option("#cond", "Lightly Played")
    page.click('[data-tab="sheets"]')
    page.locator(".bt .art").first.click()
    with page.expect_response("**/api/collection"):
        page.click('[data-act="take-foil"]')

    expect(page.locator('[data-count="foil"]')).to_have_text("1")
    page.keyboard.press("Escape")
    with page.expect_response("**/api/collection"):
        page.locator(".bt").nth(1).locator(".pip.foil").click()

    assert [(w["printing_id"], w["finish"], w["condition"]) for w in writes] == [
        ("p-one", "foil", "Lightly Played"), ("p-two", "foil", "Lightly Played")]
    assert errors == []


def test_the_modal_minus_removes_the_newest_copy_of_that_finish(open_owned):
    page, writes, errors = _open_common(open_owned)

    page.locator(".bt .art").first.click()
    with page.expect_response("**/api/collection/41*"):
        page.click('[data-act="drop-nonfoil"]')

    expect(page.locator('[data-count="nonfoil"]')).to_have_text("1")  # the older copy is left
    assert writes == ["DELETE /api/collection/41"]
    assert errors == []


def test_a_refused_add_is_undone_and_said_on_the_card(open_owned):
    page, _, errors = _open_common(open_owned, refuse="No such finish")

    page.locator(".bt .pip.foil").first.click()

    page.locator(".bt .pip-error").first.wait_for()
    assert page.locator(".bt .pip-error").first.inner_text().lower() == "no such finish"
    assert _filled(page, "foil") == [False, False, False]
    assert errors == []


def test_a_cracked_card_adds_by_pip_without_being_picked(open_owned):
    page, writes, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=1&surprise=0")
    page.wait_for_selector("#pack-grid .bt")

    assert _filled(page, "nonfoil") == [True, False]

    with page.expect_response("**/api/collection"):
        page.locator(".bt .pip.foil").first.click()

    assert [_posted(w) for w in writes] == [("p-one", "foil", "Near Mint")]
    assert writes[0]["batch"]["batch_type"] == "binder_click"
    assert _filled(page, "foil") == [True, False]
    assert page.locator(".bt.picked").count() == 0
    # The art still picks.
    page.locator(".bt .art").first.click()
    assert page.locator(".bt.picked").count() == 1
    assert errors == []


def test_a_cracked_card_is_viewed_in_the_shared_modal_without_being_picked(open_owned):
    page, writes, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=1&surprise=0")

    page.locator(".bt [data-info]").first.click()

    page.wait_for_selector(".sheet .placebar .stepper")
    assert page.locator(".bt.picked").count() == 0
    assert writes == [] and errors == []


# ── One page, two tabs ───────────────────────────────────────


def _selected_tab(page):
    return page.locator('[role="tab"][aria-selected="true"]').inner_text()


@pytest.mark.parametrize("url, tab", [
    (CRACK_URL, "Open a pack"), (PAGE_URL, "Sheets"),
    (CRACK_URL + "?k=sheets", "Sheets"), (PAGE_URL + "?k=open", "Open a pack"),
])
def test_each_address_opens_its_tab(open_owned, url, tab):
    page, _, errors = open_owned(url)
    page.wait_for_selector("#set-input:enabled")

    assert _selected_tab(page) == tab
    assert errors == []


def test_changing_tab_keeps_the_set_and_product(open_owned):
    page, _, errors = open_owned(CRACK_URL + "#set=blb&product=play")
    page.wait_for_selector("#open-btn:enabled")

    page.click('[data-tab="sheets"]')
    _wait_for_sheets(page)

    assert page.input_value("#set-input") == "Bloomburrow (BLB)"
    assert _product(page) == "play"
    page.click('[data-tab="open"]')
    assert page.locator("#open-btn:enabled").count() == 1
    assert "set=blb&product=play" in page.url and errors == []


def test_a_seeded_link_reopens_its_pack_as_it_was_left(open_owned):
    page, _, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=41&surprise=1&revealed=1")
    page.wait_for_selector("#pack-grid .bt.down")

    assert ["down" in t.get_attribute("class").split() for t in page.locator("#pack-grid .bt").all()] == [True, False]
    assert page.url.endswith("#set=blb&product=play&seed=41&surprise=1&revealed=1")
    assert errors == []


def test_turning_cards_over_is_kept_in_the_address(open_owned):
    page, _, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=41&surprise=1&revealed=")
    page.wait_for_selector("#pack-grid .bt.down")

    def down():
        return ["down" in t.get_attribute("class").split() for t in page.locator("#pack-grid .bt").all()]

    page.locator("#pack-grid .art").nth(1).click()
    assert page.url.endswith("&revealed=1")
    page.reload()
    page.wait_for_selector("#pack-grid .bt.down")
    assert down() == [True, False]

    page.click("#reveal-all-btn")
    assert page.url.endswith("&revealed=0,1")
    page.reload()
    page.wait_for_selector("#pack-grid .bt")
    assert down() == [False, False] and errors == []


@pytest.mark.parametrize("sources, shown, total", [
    ("ck", ["$0.75", "$2.00"], "$2.75"),
    ("tcg", ["$1.25"], "$1.25"),
])
def test_a_price_source_turned_off_is_not_shown_or_counted(open_owned, sources, shown, total):
    page, _, errors = open_owned(
        CRACK_URL + "#set=blb&product=play&seed=1&surprise=0", cards=_priced(),
        settings={"price_sources": sources})
    page.wait_for_selector("#pack-grid .bt")

    page.locator("#pack-grid .art").nth(0).click()
    page.locator("#pack-grid .art").nth(1).click()

    assert page.locator("#pack-grid .pr").all_inner_texts() == shown
    assert total in page.inner_text("#pack-header")
    assert page.inner_text("#pick-total") == total
    assert errors == []


def test_before_a_set_is_chosen_nothing_can_be_opened(open_owned):
    page, _, errors = open_owned(CRACK_URL)
    page.wait_for_selector("#set-input:enabled")

    assert page.inner_text("#pack-header") == "Select a set and open a pack"
    assert page.inner_text("#pick-count") == "0"
    assert "Tap a card face up to pick it." in page.inner_text(".picks")
    assert page.locator("#open-btn").is_disabled() and page.locator("#reveal-all-btn").is_disabled()
    page.click('[data-tab="sheets"]')
    assert "No booster sheets yet." in page.inner_text("#main")
    assert errors == []


def test_folded_sheets_are_read_without_cards_and_a_sheet_is_read_once(open_owned):
    requests = []
    page, _, errors = open_owned(PAGE_URL, requests=requests)
    page.wait_for_selector("#set-input:enabled")
    page.fill("#set-input", "Bloom")
    page.click("#set-dropdown button")
    _wait_for_sheets(page)

    assert [(r.get("cards"), r.get("sheet")) for r in requests] == [("0", None)]
    common = page.locator('.sec[data-sheet="playCommon"]')
    assert "2 cards" in common.inner_text() and "Foil" not in common.inner_text()
    assert page.locator(".bt").count() == 0

    common.locator("> button").click()
    common.locator(".bt").first.wait_for()
    assert [(r.get("cards"), r.get("sheet")) for r in requests[1:]] == [(None, "playCommon")]
    common.locator("> button").click()
    common.locator("> button").click()
    assert common.locator(".bt").count() == 2 and len(requests) == 2
    assert errors == []


# ── One batch a visit ────────────────────────────────────────


def test_adds_from_both_tabs_go_into_one_batch_that_can_be_reviewed(open_owned):
    page, writes, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=1&surprise=0")
    with page.expect_response("**/api/collection"):
        page.locator("#pack-grid .pip.foil").first.click()

    page.click('[data-tab="sheets"]')
    page.locator('.sec[data-sheet="playCommon"] > button').click()
    with page.expect_response("**/api/collection"):
        page.locator('.sec[data-sheet="playCommon"] .pip.nonfoil').first.click()

    first, second = (w["batch"] for w in writes)
    assert first == second
    assert first["batch_type"] == "binder_click" and first["batch_uuid"]
    assert (first["name"], first["set_code"]) == ("Bloomburrow boosters", "blb")
    assert [w["source"] for w in writes] == ["binder", "binder"]
    page.click('[data-tab="open"]')
    assert page.get_attribute("#batch-link", "href") == "/batches/7"
    assert errors == []


# ── Picks ────────────────────────────────────────────────────


def _priced():
    return [_card(1, "p-one", 1, tcg_price="1.25", ck_price="0.75", ck_url="https://ck.test/1"),
            _card(2, "p-two", 0, tcg_price=None, ck_price="2.00", ck_url="https://ck.test/2")]


def test_picks_show_their_total_copy_as_lines_and_are_kept(open_owned):
    page, _, errors = open_owned(
        CRACK_URL + "#set=blb&product=play&seed=1&surprise=0", cards=_priced(),
        permissions=["clipboard-read", "clipboard-write"])
    page.wait_for_selector("#pack-grid .bt")

    page.locator("#pack-grid .art").nth(0).click()
    page.locator("#pack-grid .art").nth(1).click()

    assert page.inner_text("#pick-total") == "$3.25"
    page.click('[data-act="copypicks"]')
    page.wait_for_selector(".toast")
    assert page.evaluate("navigator.clipboard.readText()") == "1 Card 1 (BLB) 1\n1 Card 2 (BLB) 2"
    with page.expect_response("**/api/generate"):
        page.click("#open-btn")
    assert page.inner_text("#pick-count") == "2"
    page.reload()
    page.wait_for_selector("#pack-grid .bt")
    assert page.inner_text("#pick-count") == "2" and page.inner_text("#pick-total") == "$3.25"
    assert errors == []


# ── Face down ────────────────────────────────────────────────


def test_a_face_down_card_gives_away_nothing_until_it_is_turned_over(open_owned):
    secret = _card(7, "p-secret", 3, name="Secret Dragon", foil=True, rarity="mythic",
                   border_color="borderless", tcg_price="12.34")
    page, writes, errors = open_owned(
        CRACK_URL + "#set=blb&product=play&seed=1&surprise=1", cards=[secret])
    page.wait_for_selector("#pack-grid .bt.down")
    tile = page.locator("#pack-grid .bt").first

    html = tile.evaluate("e => e.outerHTML")
    for fact in ("Secret Dragon", "p-secret", "#7", "12.34", "Foil", "foil", "mythic",
                 "data-pip", "BL", "<img"):
        assert fact not in html, fact

    tile.locator(".art").click()

    turned = tile.inner_text()
    assert "#7" in turned and "$12.34" in turned and "Foil" in turned and "BL" in turned
    # The card sits straight in its tile, as the mockup draws it: no edge around the art.
    assert tile.locator(".art img").count() == 1 and tile.locator(".frame").count() == 0
    assert tile.locator("[data-pip]").count() == 2
    assert page.locator(".bt.picked").count() == 0
    assert writes == [] and errors == []


# ── On a phone ───────────────────────────────────────────────


def test_a_phone_holds_the_page_without_scrolling_sideways(open_owned):
    page, _, errors = open_owned(
        CRACK_URL + "#set=blb&product=play&seed=1&surprise=0", cards=_priced(),
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    page.wait_for_selector("#pack-grid .bt")
    page.locator("#pack-grid .art").first.tap()

    def fits():
        return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    assert fits()
    # As the mockup: the pip row is one line, its number clear of the first pip, and a row
    # wider than its column widens the art with it rather than wrapping.
    tiles = page.locator("#pack-grid .bt").evaluate_all("""els => els.map(e => {
        const row = e.querySelector('.pips'), items = [...row.children].map(c => c.getBoundingClientRect()).filter(r => r.width);
        return {column: e.getBoundingClientRect().width, art: e.querySelector('.art').getBoundingClientRect().width,
                row: row.scrollWidth, gap: items[1].left - items[0].right,
                drop: Math.max(...items.map(r => r.top + r.height / 2)) - Math.min(...items.map(r => r.top + r.height / 2))};
    })""")
    assert all(t["drop"] < 2 and t["gap"] >= 3.9 for t in tiles), tiles
    assert all(abs(t["art"] - max(t["column"], t["row"])) <= 1 for t in tiles)
    assert page.evaluate("Math.max(...[...document.querySelectorAll('#pack-grid .art')]"
                         ".map(e => e.getBoundingClientRect().right))") <= 390
    for label in ("Reveal all", "Open a pack"):
        assert page.locator(f"button.btn:has-text('{label}')").is_visible()
    assert page.locator("#surprise").is_visible()
    assert page.locator("text=⋯").count() == 0
    row = page.locator(".pick").first.inner_text()
    assert "$1.25" in row and "0.75" not in row

    page.tap('[data-tab="sheets"]')
    page.locator('.sec[data-sheet="playCommon"] > button').tap()
    page.wait_for_selector(".sec .bt")
    assert fits() and errors == []


# ── The card sheet and the toast, as the design's parts behave ──


def _open_details(open_owned, **kwargs):
    page, writes, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=1&surprise=0", **kwargs)
    page.locator(".bt [data-info]").first.click()
    page.wait_for_selector(".sheet .cardsheet")
    return page, writes, errors


def test_the_modal_shows_the_printings_copies_price_history_and_flavor(open_owned):
    page, _, errors = _open_details(open_owned)

    expect(page.locator(".sheet .copyline[data-c]")).to_have_count(2)
    expect(page.locator(".sheet .pricebox svg")).to_have_count(1)
    assert page.inner_text(".sheet .flavor") == "It grows."
    page.locator(".sheet .copyline .cond").first.click()
    assert page.locator(".copypanel[data-copy='41']").count() == 1
    assert errors == []


def test_the_card_is_drawn_whole_and_nothing_in_it_moves_when_the_prices_come(open_owned):
    page, _, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=1&surprise=0")
    held = []
    page.route("**/api/price-history/**", lambda route: held.append(route))
    page.locator(".bt [data-info]").first.click()
    sheet = page.locator(".sheet")
    sheet.locator(".cardsheet").wait_for()
    assert sheet.locator(".copyline[data-c]").count() == 2

    def placed():
        return [x.bounding_box()["y"] for x in sheet.locator(".sect-head h2, .copyline, .pricebox").all()]

    before = placed()
    for route in held:
        route.fallback()
    expect(sheet.locator(".pricebox svg")).to_have_count(1)
    assert placed() == before
    assert errors == []


def test_the_modal_wants_the_printing_that_was_tapped(open_owned):
    page, writes, errors = _open_details(open_owned)

    with page.expect_response(lambda r: r.url.endswith("/api/wishlist")):
        page.click('.sheet .cardsheet-foot [data-act="want"]')

    assert writes == [("/api/wishlist", {"name": "Card 1", "set_code": "blb", "collector_number": "1"})]
    assert errors == []


@pytest.mark.parametrize("status, menu, item, posted", [
    ("owned", '.copypanel [data-do="status"]', "List", ("/api/collection/41/dispose", {"new_status": "listed"})),
    ("ordered", None, '.copypanel [data-do="receive"]', ("/api/collection/41/receive", None)),
    ("owned", '.cardsheet [data-act="sell"]', "Mark sold", ("/api/collection/41/dispose", {"new_status": "sold"})),
])
def test_a_write_from_the_modal_updates_the_pips(open_owned, status, menu, item, posted):
    held = [_copy(41, status=status)]
    page, writes, errors = _open_details(open_owned, held=held)
    if not menu or "copypanel" in menu:
        page.locator(".sheet .copyline .cond").click()
    else:
        page.locator(".sheet .copyline .cond").wait_for()

    if menu:
        page.click(menu)
        page.click(f'.menu-list button:has-text("{item}")')
    held.clear()
    with page.expect_response(f"**{posted[0]}"):
        page.click(".sheet-form [type=submit]" if menu else item)
    expect(page.locator(".sheet .copyline[data-c]")).to_have_count(0)
    expect(page.locator(".sheet .working")).to_have_count(0)

    assert writes == [posted]
    assert _filled(page, "nonfoil") == [False, False] and errors == []


def _delete(page, answer="Delete"):
    page.click('.sheet [data-do="more"]')
    page.click('.menu-list button:has-text("Delete copy")')
    page.click(f'.sheet-form button:has-text("{answer}")')


def test_a_copy_is_deleted_only_once_confirmed(open_owned):
    page, writes, errors = _open_details(open_owned)
    page.locator(".sheet .copyline .cond").first.click()

    _delete(page, "Cancel")
    assert writes == []
    with page.expect_response("**/api/collection/41*"):
        _delete(page)

    assert writes == ["DELETE /api/collection/41"] and errors == []


def test_deleting_a_copy_added_this_visit_uncounts_it(open_owned):
    page, _, errors = open_owned(
        CRACK_URL + "#set=blb&product=play&seed=1&surprise=0", held=[_copy(90, finish="foil")])
    with page.expect_response("**/api/collection"):
        page.locator(".bt .pip.foil").first.click()
    assert "1 added this visit" in page.inner_text(".visit-line")

    page.locator(".bt [data-info]").first.click()
    page.locator(".sheet .copyline .cond").first.click()
    with page.expect_response("**/api/collection/90*"):
        _delete(page)
    page.wait_for_selector(".visit-line:has-text('0 added this visit')")

    assert errors == []


def test_surprise_hides_and_shows_the_pack_on_screen(open_owned):
    page, _, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=1&surprise=0")
    page.wait_for_selector("#pack-grid .bt")

    page.check("#surprise")
    assert page.locator("#pack-grid .bt.down").count() == 2 and "surprise=1" in page.url
    page.uncheck("#surprise")
    assert page.locator("#pack-grid .bt.down").count() == 0 and "surprise=0" in page.url
    assert errors == []


def test_a_query_link_reopens_as_it_was_last_left(open_owned):
    page, _, errors = open_owned(CRACK_URL + "?set=blb&product=play&seed=1&surprise=1")
    page.locator("#pack-grid .art").first.click()

    page.reload()
    page.wait_for_selector("#pack-grid .bt")

    assert page.locator("#pack-grid .bt.down").count() == 1 and errors == []


# ── What outlasts a change of choice ─────────────────────────


def test_an_add_from_a_pack_left_on_screen_is_filed_under_its_own_set(open_owned):
    page, writes, errors = open_owned(
        CRACK_URL + "#set=blb&product=play&seed=1&surprise=0",
        sets=SETS + [{"code": "dsk", "name": "Duskmourn"}])
    page.wait_for_selector("#pack-grid .bt")

    page.fill("#set-input", "Dusk")
    page.click("#set-dropdown button")
    with page.expect_response("**/api/collection"):
        page.locator("#pack-grid .pip.foil").first.click()

    assert (writes[0]["batch"]["name"], writes[0]["batch"]["set_code"]) == ("Bloomburrow boosters", "blb")
    assert errors == []


def test_an_opened_sheet_that_answers_after_the_product_changed_draws_nothing(open_owned):
    page, _, errors = open_owned(PAGE_URL + "#set=blb&product=play")
    _wait_for_sheets(page)
    page.evaluate(_DELAY_PRODUCT, ["play&sheet", 500])

    page.click('.sec[data-sheet="playCommon"] > button')
    page.click('[data-product="collector"]')
    page.wait_for_timeout(1200)

    assert page.locator(".bt").count() == 0
    assert page.locator('.sec > button[aria-expanded="true"]').count() == 1  # the variants
    assert errors == []


def test_a_sheet_that_cannot_be_read_folds_again_and_says_why(open_owned):
    page, _, errors = open_owned(PAGE_URL + "#set=blb&product=play", refuse_sheet="No such sheet")
    _wait_for_sheets(page)

    page.click('.sec[data-sheet="playCommon"] > button')

    page.wait_for_selector(".toast:has-text('No such sheet')")
    assert page.get_attribute('.sec[data-sheet="playCommon"] > button', "aria-expanded") == "false"
    assert "Loading" not in page.inner_text("#main")
    assert errors == []


# ── What the page says and keeps ─────────────────────────────


def test_the_pack_header_states_its_facts_and_the_age_of_the_prices(open_owned):
    url = CRACK_URL + "#set=blb&product=play&seed=1&surprise=0"
    page, _, errors = open_owned(url, cards=_priced())
    page.wait_for_selector("#pack-grid .bt")

    facts = page.inner_text("#pack-header")
    for fact in ("BLB play", "2 cards", "variant 1, 100%", "$3.25", "Prices: not loaded"):
        assert fact in " ".join(facts.split()), fact

    priced, _, _ = open_owned(url, priced_at="2020-01-01T00:00:00Z")
    priced.wait_for_selector("#pack-grid .bt")
    assert re.search(r"Prices: \d+d ago", priced.inner_text("#pack-header"))
    assert errors == []


def test_cards_a_row_changes_both_grids_and_is_kept(open_owned):
    page, _, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=1&surprise=0")
    page.wait_for_selector("#pack-grid .bt")

    def columns(selector):
        return page.locator(selector).first.evaluate("e => e.style.getPropertyValue('--gcols')")

    assert columns("#pack-grid") == "5"
    page.click('[aria-label="More a row"]')
    page.click('[aria-label="More a row"]')
    page.click('[aria-label="Fewer a row"]')
    assert columns("#pack-grid") == "6"

    page.reload()
    page.wait_for_selector("#pack-grid .bt")
    assert columns("#pack-grid") == "6"
    page.click('[data-tab="sheets"]')
    page.locator('.sec[data-sheet="playCommon"] > button').click()
    page.wait_for_selector(".sec .bt")
    assert columns(".sec .bgrid") == "7" and errors == []


def test_the_condition_chosen_in_the_bar_is_what_a_pip_and_the_card_sheet_use(open_owned):
    page, writes, errors = open_owned(CRACK_URL + "#set=blb&product=play&seed=1&surprise=0")
    page.wait_for_selector("#pack-grid .bt")

    page.select_option("#cond", "Heavily Played")
    with page.expect_response("**/api/collection"):
        page.locator("#pack-grid .pip.foil").first.click()
    page.locator("#pack-grid [data-info]").first.click()

    assert writes[0]["condition"] == "Heavily Played"
    expect(page.locator(".sheet .placebar")).to_contain_text("in Heavily Played")
    assert errors == []


def test_a_sheet_lists_the_main_set_first_then_the_rarer_then_the_heavier(open_owned):
    page, _, errors = open_owned(PAGE_URL)
    cards = [_card(1, "a", 0, weight=1), _card(2, "b", 0, weight=3),
             _card(3, "c", 0, rarity="rare"), _card(4, "d", 0, rarity="mythic", set_code="spg")]
    page.route("**/api/sheets*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(_narrow(
            {**_owned_sheets_payload(), "sheets": {"playCommon": {
                "foil": False, "total_weight": 6, "card_count": 4, "cards": cards}}},
            parse_qs(urlparse(route.request.url).query)))))
    page.wait_for_selector("#set-input:enabled")
    page.fill("#set-input", "Bloom")
    page.click("#set-dropdown button")

    page.click('.sec[data-sheet="playCommon"] > button')
    page.wait_for_selector(".sec .bt")

    assert [h.split(" (")[0] for h in page.locator(".sub h3").all_text_contents()] == [
        "Rare: 1/6 each", "Common: 3/6 each", "Common: 1/6 each", "SPG Mythic: 1/6 each"]
    assert errors == []


def test_a_link_can_name_the_open_sheets_and_the_picks(open_owned):
    requests = []
    page, _, errors = open_owned(PAGE_URL + "?open=playWildcard#set=blb&product=play", requests=requests)
    page.wait_for_selector('.sec[data-sheet="playWildcard"] .bt')
    assert [r.get("sheet") for r in requests[1:]] == ["playWildcard"]

    linked, _, more = open_owned(
        CRACK_URL + "?pick=1#set=blb&product=play&seed=1&surprise=0", cards=_priced())
    linked.wait_for_selector("#pack-grid .bt.picked")
    assert linked.inner_text("#pick-count") == "1" and "Card 2" in linked.inner_text(".picks")
    # Following a link alone stores nothing.
    assert linked.evaluate("localStorage.getItem('crackPackPicks')") is None
    assert errors == [] and more == []


# ── Built from the shared parts ──────────────────────────────


def _media_free(css):
    """The stylesheet without its `(hover: hover)` blocks."""
    return re.sub(r"@media \(hover: hover\)\s*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)


@pytest.mark.parametrize("path", ["/crack", "/sheets"])
def test_the_page_is_built_from_the_shared_parts(server, path):  # noqa: F811
    conn = http.client.HTTPConnection(*server.server_address, timeout=10)
    conn.request("GET", path)
    response = conn.getresponse()
    html = response.read().decode()
    conn.close()
    assert response.status == 200

    assert 'class="site" data-current="/sets"' in html
    for asset in ("tokens.css", "components.css", "theme.js", "components.js", "card-parts.js"):
        stem, _, suffix = asset.rpartition(".")
        assert re.search(rf'="/static/{stem}(\.[0-9a-f]+)?\.{suffix}"', html), asset
    # The tile and the card sheet are the card parts', never the page's own markup.
    for part in ('class="btn', 'class="tabs"', "DD.card.binderTile(", "DD.card.modal("):
        assert part in html, part
    assert not re.search(r'class="(bt|pips)[ "$]', html)
    styles = "".join(re.findall(r"<style>(.*?)</style>", html, re.S))
    assert styles and ":hover" not in _media_free(styles)
    assert [f for f in lint(STATIC) if f.file == "boosters.html"] == []


def test_the_cards_a_row_control_is_sized_as_the_mockup_draws_it(open_owned):
    page, _, errors = open_owned(CRACK_URL, viewport={"width": 1440, "height": 813})
    page.wait_for_selector(".packbar .cols button")
    button, shown = (page.locator(f".packbar .cols .stepper {tag}").first for tag in ("button", "span"))
    row = page.evaluate("parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--row'))")
    assert button.bounding_box()["width"] == row
    assert shown.bounding_box()["width"] < row / 2
    assert errors == []


def test_removing_an_older_copy_neither_names_the_batch_nor_lowers_the_visits_count(open_owned):
    page, writes, errors = open_owned(
        CRACK_URL + "#set=blb&product=play&seed=1&surprise=0",
        sets=SETS + [{"code": "dsk", "name": "Duskmourn"}])

    # A copy owned before the visit starts no batch and is not one of its adds.
    page.locator("#pack-grid [data-info]").first.click()
    page.locator('.sheet [data-act="drop-nonfoil"]').click()
    page.wait_for_selector(".toast")
    assert page.inner_text(".visit-line") == "Nothing added yet"
    page.keyboard.press("Escape")

    page.fill("#set-input", "Dusk")
    page.click("#set-dropdown button")
    with page.expect_response("**/api/generate"):
        page.click("#open-btn")
    with page.expect_response("**/api/collection"):
        page.locator("#pack-grid .pip.foil").first.click()
    assert writes[-1]["batch"]["set_code"] == "dsk"

    page.locator("#pack-grid [data-info]").first.click()
    with page.expect_response("**/api/collection/7*"):
        page.locator('.sheet [data-act="drop-nonfoil"]').click()
    assert page.inner_text(".visit-line").startswith("1 added this visit")
    assert errors == []

def test_a_pick_is_removed_from_the_panel_or_the_card_sheet_and_stays_removed(open_owned):
    page, _, errors = open_owned(
        CRACK_URL + "#set=blb&product=play&seed=1&surprise=0", cards=_priced())
    page.wait_for_selector("#pack-grid .bt")

    def held():
        total = page.locator("#pick-total")
        return page.inner_text("#pick-count"), total.inner_text() if total.count() else None

    def from_the_sheet(card, label):
        page.locator("#pack-grid [data-info]").nth(card).click()
        page.locator(f".sheet [data-act=pickone]:text-is('{label}')").click()

    from_the_sheet(0, "Pick")
    from_the_sheet(1, "Pick")
    assert held() == ("2", "$3.25")
    from_the_sheet(0, "Unpick")
    assert held() == ("1", "$2.00")
    page.locator("#pack-grid .art").nth(0).click()
    page.click('[data-unpick="0"]')
    assert held() == ("1", "$1.25")
    page.reload()
    page.wait_for_selector("#pack-grid .bt")
    assert held() == ("1", "$1.25")
    page.click('[data-act="clearpicks"]')
    page.reload()
    page.wait_for_selector("#pack-grid .bt")
    assert held() == ("0", None)
    assert errors == []
