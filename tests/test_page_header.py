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
