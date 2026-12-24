"""Every routed page opens with exactly one shared site header.

Served through the real page handler on a bare socket, read as markup: no
browser, so the whole sweep is a few dozen small GETs.
"""

import contextlib
import http.client
import re
import threading
from functools import partial
from html.parser import HTMLParser
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.cli.page_routes import PAGE_ROUTES
from mtg_collector.db.schema import init_db
from tests.legacy_handler import BoundCrackPackHandler

STATIC = Path(cps.__file__).resolve().parent.parent / "static"

#: One URL per parametrized route (a prefix is not a page). The id need not resolve.
SAMPLES = {
    "/deck-builder/": "/deck-builder/1",
    "/decks/": "/decks/1",
    "/deck-groups/": "/deck-groups/1",
    "/sets/": "/sets/fdn",
    "/card/": "/card/fdn/1",
    "/batches/": "/batches/1",
    "/orders/": "/orders/1",
    "/cubes/": "/cubes/1",
    "/binders/": "/binders/1",
    "/boxes/": "/boxes/1",
}
PATHS = [SAMPLES[r.path] if r.parametrized else r.path for r in PAGE_ROUTES]


class _Scan(HTMLParser):
    """Counts the shared site header, `.site`."""

    def __init__(self):
        super().__init__()
        self.header_elements = 0
        self.new_headers = 0
        self.in_new_header = 0
        self.new_header_content = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if self.in_new_header:
            self.new_header_content = True
            self.in_new_header += tag == "div"
        elif "site" in classes:
            self.new_headers += 1
            self.in_new_header = 1
        if tag == "header":
            self.header_elements += 1

    def handle_data(self, data):
        if self.in_new_header and data.strip():
            self.new_header_content = True

    def handle_endtag(self, tag):
        if self.in_new_header and tag == "div":
            self.in_new_header -= 1


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    db = tmp_path_factory.mktemp("pages") / "c.sqlite"
    conn = cps.sqlite3.connect(db)
    init_db(conn)
    conn.close()
    handler = partial(BoundCrackPackHandler, None, STATIC, str(db))
    httpd = cps.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        stopper = threading.Thread(target=httpd.shutdown, daemon=True)
        stopper.start()
        stopper.join(timeout=5)
        with contextlib.suppress(Exception):
            httpd.server_close()
        thread.join(timeout=5)


def _header_problems(html):
    """Why a page's site header is not exactly the shared one; empty when it is.

    It is an empty `.site` that components.js fills, so its links are written once and
    cannot differ between pages.
    """
    scan = _Scan()
    scan.feed(html)
    problems = []
    if scan.new_headers != 1:
        problems.append(f"{scan.new_headers} .site elements")
    if scan.new_header_content:
        problems.append("a .site that writes its own content")
    for asset, suffix in [("components", "css"), ("components", "js")]:
        if not re.search(rf'="/static/{asset}(\.[0-9a-f]+)?\.{suffix}"', html):
            problems.append(f"a .site without {asset}.{suffix}")
    if scan.header_elements:
        problems.append("a bare <header> bar")
    return problems


def _get(server, path):
    conn = http.client.HTTPConnection(*server.server_address, timeout=10)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode()
    finally:
        conn.close()


@pytest.mark.parametrize("path", PATHS)
def test_every_routed_page_opens_with_the_shared_site_header(server, path):
    status, html = _get(server, path)
    assert status == 200
    assert _header_problems(html) == [], path
    styles = re.sub(r"/\*.*?\*/", "", "".join(re.findall(r"<style>(.*?)</style>", html, re.S)), flags=re.S)
    assert not re.search(r"(^|[\s,}{])header\s*[{,]", styles), f"{path}: page-local `header {{` style"


NEW = '<div class="site" data-current="/cubes"></div>'
NEW_ASSETS = '<link rel="stylesheet" href="/static/components.css"><script src="/static/components.js"></script>'


def test_one_shared_header_alone_passes():
    assert _header_problems(NEW_ASSETS + NEW) == []


@pytest.mark.parametrize("markup", [
    "<main></main>",
    NEW_ASSETS + NEW + NEW,
    NEW_ASSETS + '<div class="site"><a href="/decks">Decks</a></div>',
    NEW,
], ids=["neither", "two", "own-links", "no-assets"])
def test_anything_else_fails(markup):
    assert _header_problems(markup)


def test_every_sample_url_is_under_a_parametrized_route():
    """A sample for a route that is not there is never visited, so it would pass unseen."""
    assert set(SAMPLES) == {r.path for r in PAGE_ROUTES if r.parametrized}


def test_no_stylesheet_styles_a_bare_header():
    for css in STATIC.glob("*.css"):
        rules = re.sub(r"/\*.*?\*/", "", css.read_text(), flags=re.S)
        assert not re.search(r"(^|[\s,}{])header\s*[{,]", rules), css.name


def test_home_opens_with_the_new_site_header_and_no_page_header(server):
    """Home draws no page header: the shared site header is the only bar it has."""
    _, html = _get(server, "/")
    scan = _Scan()
    scan.feed(html)
    assert scan.new_headers == 1
    assert not _header_problems(html)
    assert not re.search(r'class="(?:[^"]* )?phead(?: [^"]*)?"', html)
    assert not re.search(r"<button[^>]*>\s*⋯", html)
    for asset, suffix in [("tokens", "css"), ("components", "css"), ("theme", "js")]:
        assert re.search(rf'="/static/{asset}(\.[0-9a-f]+)?\.{suffix}"', html), asset
    # The `.site` is empty markup; the link to / is the one components.js writes into it.
    assert '<a class="brand" href="/">' in (STATIC / "components.js").read_text()


#: The section each page is in, by the address of its index. Home and the search help are in none.
SECTIONS = {
    "/collection": ["/collection", "/card/fdn/1"], "/decks": ["/decks", "/decks/1", "/deck-builder", "/deck-groups/1"],
    "/cubes": ["/cubes", "/cubes/1"], "/binders": ["/binders", "/binders/1"], "/boxes": ["/boxes", "/boxes/1"],
    "/sealed": ["/sealed"], "/orders": ["/orders", "/orders/1"], "/sets": ["/sets", "/sets/fdn", "/set-value"],
    "/upload": ["/upload", "/batches", "/batches/1"],
}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def visit(browser, server):
    contexts = []

    def open_page(path, width=1280):
        context = browser.new_context(base_url="http://%s:%d" % server.server_address, viewport={"width": width, "height": 800})
        contexts.append(context)
        page = context.new_page()
        page.route("https://**", lambda route: route.abort())
        page.goto(path)
        page.locator(".site .brand").wait_for()
        return page

    yield open_page
    for context in contexts:
        context.close()


@pytest.mark.parametrize("index, path", [(i, p) for i, paths in SECTIONS.items() for p in paths])
def test_on_a_phone_the_bar_names_the_section_and_links_to_it(visit, index, path):
    page = visit(path, 390)
    section = page.locator(".site .section")
    expect(section).to_be_visible()
    assert section.get_attribute("href") == index
    assert section.inner_text() == page.locator(".site nav [aria-current=page]").text_content()
    assert page.locator(".crumb").count() == 0
    assert page.locator(".site").evaluate("s => s.scrollWidth <= s.clientWidth")


def test_with_the_links_showing_the_section_is_not_said_twice(visit):
    page = visit("/binders")
    expect(page.locator(".site nav a[href='/binders']")).to_be_visible()
    expect(page.locator(".site .section")).to_be_hidden()


@pytest.mark.parametrize("width", [1280, 390])
@pytest.mark.parametrize("how", ["button", "key"])
def test_the_bar_searches_the_collection_from_any_page(visit, how, width):
    page = visit("/binders", width)
    page.locator(".sbtn").click() if how == "button" else page.keyboard.press("/")
    field = page.locator(".sform input")
    expect(field).to_be_focused()
    assert field.input_value() == ""
    if width == 390:
        bar, form = (page.locator(s).bounding_box() for s in (".site", ".sform"))
        assert (form["x"], form["width"]) == (bar["x"], bar["width"])
    page.keyboard.type("t:dragon c:r")
    page.keyboard.press("Enter")
    page.wait_for_url("**/collection?q=t%3Adragon+c%3Ar")
    expect(page.locator("#search-input")).to_have_value("t:dragon c:r")


@pytest.mark.parametrize("shut", ["Escape", ".sclose"])
def test_the_bars_search_closes_and_forgets_what_was_typed(visit, shut):
    page = visit("/binders", 390)
    page.keyboard.press("/")
    page.keyboard.type("abc")
    page.keyboard.press(shut) if shut == "Escape" else page.locator(shut).click()
    expect(page.locator(".sform")).to_be_hidden()
    expect(page.locator(".sbtn")).to_be_focused()
    page.keyboard.press("/")
    expect(page.locator(".sform input")).to_have_value("")
    page.keyboard.press("Enter")
    page.wait_for_url("**/collection")


def test_a_slash_typed_in_a_field_or_over_a_sheet_does_not_open_the_search(visit):
    page = visit("/binders")
    page.locator("#q").fill("a")
    page.locator("#q").press("/")
    expect(page.locator("#q")).to_have_value("a/")
    expect(page.locator(".sform")).to_be_hidden()
    page.locator(".site .settings").click()
    page.keyboard.press("/")
    expect(page.locator(".sform")).to_be_hidden()


@pytest.mark.parametrize("how", ["button", "key"])
def test_on_the_collection_the_search_is_the_pages_own_box(visit, how):
    page = visit("/collection")
    page.locator(".sbtn").click() if how == "button" else page.keyboard.press("/")
    expect(page.locator("#search-input")).to_be_focused()
    expect(page.locator(".sform")).to_be_hidden()
