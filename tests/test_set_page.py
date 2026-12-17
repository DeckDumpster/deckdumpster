"""The set page, /sets/:set_code.

Tier 1 -- the real `set_browse.html` in Chromium with `/api/set-browse/fra` answered by
`page.route`. No container, no network.

To run: uv run pytest tests/test_set_page.py -v
"""

import json
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import sync_playwright

from mtg_collector.cli import crack_pack_server as cps

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
BASE = "https://setpage.test"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}


def _row(number, name, section, owned=0, *, rarity="rare", price="1.00", wishlist_id=None):
    return {
        "printing_id": f"p{number}", "set_code": "fra", "collector_number": number,
        "number_sortable": int(number), "section": section, "name": name, "rarity": rarity,
        "image_uri": "", "type_line": "Creature — Human", "mana_cost": "{1}{U}", "cmc": 2,
        "finishes": ["nonfoil", "foil"], "foil_kinds": [], "frame_effects": None,
        "border_color": "black", "full_art": False, "promo": section == "promo",
        "owned": [{"finish": "nonfoil", "qty": owned}, {"finish": "foil", "qty": 0}],
        "qty": owned, "wishlist_id": wishlist_id, "tcg_price": price, "ck_price": None, "ck_url": None,
    }


def _payload():
    rows = [
        _row("1", "Delver", "base", 1, rarity="common"),
        _row("2", "Snapcaster", "base", price="5.00"),
        _row("3", "Liliana", "extended", wishlist_id=9, price="20.00"),
        _row("4", "Delver Promo", "promo"),
    ]
    return {
        "rows": rows, "total": len(rows), "limit": 1000, "offset": 0,
        "set": {"set_code": "fra", "set_name": "Fra", "released_at": "2024-03-01"},
        "owned_base": 1, "total_base": 2, "owned_all": 1, "total_all": 4,
    }


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def site(browser):
    """Open the page at a width; `site.posts` is what it wrote."""
    contexts = []

    class Site:
        posts = []
        payload = _payload()

        def _fulfill(self, route):
            request, path = route.request, urlparse(route.request.url).path
            if request.method == "POST":
                body = json.loads(request.post_data)
                self.posts.append((path, body))
                answer = ({"added": [{"id": 1, "printing_id": "p2"}], "errors": []}
                          if path == "/api/wishlist/bulk" else {"id": 5, "batch_id": 3})
                route.fulfill(json=answer)
            elif path == "/api/settings":
                route.fulfill(json={})
            elif path == "/api/set-browse/fra":
                route.fulfill(json=self.payload)
            else:
                file = STATIC / ("set_browse.html" if path == "/sets/fra" else path.removeprefix("/static/"))
                if file.is_file():
                    route.fulfill(content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"),
                                  body=file.read_bytes())
                else:
                    route.fulfill(status=404, body="")

        def open(self, width=1280, query="", stored=None):
            ctx = browser.new_context(viewport={"width": width, "height": 844})
            contexts.append(ctx)
            ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/*", self._fulfill)
            page.add_init_script("window.__opened = []; window.open = u => window.__opened.push(u);")
            if stored is not None:
                page.add_init_script(f"localStorage.setItem('setsGridCols', '{stored}')")
            page.goto(f"{BASE}/sets/fra{query}")
            page.wait_for_selector(".bt, .ctable, .empty button")
            assert not errors, f"page threw: {errors}"
            return page

    yield Site()
    for ctx in contexts:
        ctx.close()


def _names(page):
    return [t.get_attribute("title") for t in page.locator(".bt .art").all()]


def _meters(page):
    return page.locator(".meters .num").all_inner_texts()


def test_header_sections_and_tile(site):
    page = site.open()
    assert page.locator("h1").inner_text() == "Fra"
    assert page.locator("h1 .ss-fra").count() == 1
    assert page.locator(".crumb").evaluate(
        "c => c.textContent + getComputedStyle(c, '::after').content") == 'Sets" /"'
    assert _meters(page) == ["1 / 2", "1 / 4"]
    assert page.locator(".actions .btn-primary").inner_text() == "Buy 3 missing ▾"
    assert page.locator(".sec h2").evaluate_all("hs => hs.map(h => h.textContent)") == ["Base set2", "Extended1", "Promos1"]
    assert page.locator(".bt .pips .cn").first.inner_text() == "#1"
    assert page.locator(".bt.need").count() == 2
    assert page.locator(".bt.want .badge-warn").inner_text() == "Want"


@pytest.mark.parametrize("q,names", [
    ("is:have", ["Delver"]),
    ("is:need", ["Snapcaster", "Liliana", "Delver Promo"]),
    ("section:promo", ["Delver Promo"]),
    ("delver is:need", ["Delver Promo"]),
])
def test_the_search_is_the_filter_and_leaves_the_meters(site, q, names):
    page = site.open()
    page.fill("#q", q)
    assert _names(page) == names
    assert _meters(page) == ["1 / 2", "1 / 4"]
    assert f"q={q.split()[0].replace(':', '%3A')}" in page.url


def test_a_search_with_nothing_offers_to_clear(site):
    page = site.open(query="?q=zzzz")
    page.click("text=Clear search")
    assert len(_names(page)) == 4
    assert "q=" not in page.url


@pytest.mark.parametrize("group,headings", [
    ("Rarity", ["Rare", "Common"]), ("Have / need", ["Need", "Have"]), ("None", []),
])
def test_group_by(site, group, headings):
    page = site.open()
    page.click("#viewmore")
    page.click(f".menu-list >> text={group}")
    assert [h.split("\n")[0].rstrip("0123456789") for h in page.locator(".sec h2").all_inner_texts()] == headings
    assert _meters(page) == ["1 / 2", "1 / 4"]


def test_sort_by_price_dearest_first(site):
    page = site.open(query="?group=none&sort=price&dir=desc")
    assert _names(page)[:2] == ["Liliana", "Snapcaster"]


def test_a_pip_adds_in_the_visits_condition_into_one_batch(site):
    page = site.open()
    page.click("#cond")
    page.click(".menu-list >> text=Lightly Played")
    page.click('[data-tile="1"] [data-pip="foil"]')
    page.wait_for_selector("#batch-link")
    page.click('[data-tile="2"] [data-pip="nonfoil"]')
    page.wait_for_function("document.querySelector('#visit b').textContent === '2'")
    adds = [body for path, body in site.posts if path == "/api/collection"]
    assert [(a["printing_id"], a["finish"], a["condition"]) for a in adds] == [
        ("p2", "foil", "Lightly Played"), ("p3", "nonfoil", "Lightly Played")]
    assert adds[0]["batch"] == adds[1]["batch"]
    assert adds[0]["batch"]["batch_type"] == "binder_click"
    assert page.get_attribute("#batch-link", "href") == "/batches/3"
    assert _meters(page) == ["2 / 2", "3 / 4"]


def test_buy_missing_on_tcgplayer(site):
    page = site.open()
    page.click(".actions .btn-primary")
    page.click(".menu-list >> text=TCGplayer: 3 cards, about $26.00")
    [url] = page.evaluate("window.__opened")
    assert url.startswith("https://www.tcgplayer.com/massentry?")
    assert "Snapcaster" in url and "Liliana" in url and "1%20Delver%20%5BFRA%5D" not in url


def test_card_kingdom_and_the_missing_list_go_to_the_clipboard(site):
    page = site.open()
    page.click(".actions .btn-primary")
    page.click(".menu-list >> text=Card Kingdom")
    page.wait_for_function("window.__opened.length === 1")
    assert page.evaluate("window.__opened[0]") == "https://www.cardkingdom.com/builder"
    assert page.evaluate("navigator.clipboard.readText()") == "1 Snapcaster\n1 Liliana\n1 Delver Promo"
    page.click('.actions [aria-label="More"]')
    page.click(".menu-list >> text=Copy the missing list")
    page.wait_for_selector(".toast >> text=Copied 3 lines")
    assert page.evaluate("navigator.clipboard.readText()") == (
        "1 Snapcaster (FRA) 2\n1 Liliana (FRA) 3\n1 Delver Promo (FRA) 4")


def test_wishlisting_skips_what_is_already_wanted(site):
    page = site.open()
    page.click(".actions .btn-primary")
    page.click(".menu-list >> text=Add the 2 to the wishlist")
    page.wait_for_selector(".toast >> text=Added 1")
    [(_, body)] = site.posts
    assert [c["collector_number"] for c in body["cards"]] == ["2", "4"]


def test_the_other_actions_are_links(site):
    page = site.open()
    page.click('.actions [aria-label="More"]')
    links = {a.inner_text(): a.get_attribute("href") for a in page.locator(".menu-list a").all()}
    assert links == {"Set value": "/set-value?s=fra", "Open a booster…": "/crack#set=fra",
                     "Build a set cube…": "/cubes?set=fra"}


def test_nothing_missing_reads_complete(site):
    site.payload = _payload()
    site.payload["rows"] = site.payload["rows"][:1]
    site.payload["total"] = 1
    page = site.open()
    assert page.locator(".actions .badge-ok").inner_text() == "Complete"
    assert page.locator(".actions .btn-primary").count() == 0


@pytest.mark.parametrize("width,stored,query,cols", [
    (1280, None, "", "6"), (390, None, "", "3"), (599, None, "", "3"), (600, None, "", "6"),
    (1280, 8, "", "8"), (1280, 8, "?cols=10", "10"), (390, 8, "", "3"), (390, None, "?cols=2", "2"),
])
def test_cards_a_row(site, width, stored, query, cols):
    page = site.open(width, query, stored)
    assert page.evaluate(
        "getComputedStyle(document.querySelector('.binder')).getPropertyValue('--gcols').trim()") == cols


@pytest.mark.parametrize("view", ["grid", "list", "compact"])
def test_a_phone_never_scrolls_sideways_and_dots_hold_every_action(site, view):
    page = site.open(390, f"?view={view}")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not page.locator(".actions .btn-primary").is_visible()
    page.click('.actions [aria-label="More"]')
    assert page.locator(".menu-list >> text=Buy 3 missing").is_visible()
    page.click(".menu-list >> text=Buy 3 missing")
    assert page.locator(".menu-list >> text=Card Kingdom").is_visible()


def test_a_list_row_carries_the_pips(site):
    page = site.open(query="?view=list")
    page.click('.trow[data-i="1"] [data-pip="nonfoil"]')
    page.wait_for_selector("#batch-link")
    assert site.posts[0][1]["printing_id"] == "p2"
