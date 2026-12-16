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
    """Counts both shared site headers: today's `.site-header` and the design system's `.site`."""

    def __init__(self):
        super().__init__()
        self.site_headers = 0
        self.in_site_header = 0
        self.home_link_in_site_header = False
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
        if self.in_site_header:
            if tag == "div":
                self.in_site_header += 1
            if tag == "a" and a.get("href") == "/":
                self.home_link_in_site_header = True
        elif "site-header" in classes:
            self.site_headers += 1
            self.in_site_header = 1
        if tag == "header":
            self.header_elements += 1

    def handle_data(self, data):
        if self.in_new_header and data.strip():
            self.new_header_content = True

    def handle_endtag(self, tag):
        if self.in_new_header and tag == "div":
            self.in_new_header -= 1
        if self.in_site_header and tag == "div":
            self.in_site_header -= 1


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
    """Why a page's site header is not exactly one of the two shared ones; empty when it is.

    Today's header is markup the page carries. The new one is an empty `.site` that
    components.js fills, so its links are written once and cannot differ between pages.
    """
    scan = _Scan()
    scan.feed(html)
    problems = []
    if scan.site_headers + scan.new_headers != 1:
        problems.append(f"{scan.site_headers} .site-header and {scan.new_headers} .site elements")
    if scan.site_headers and not scan.home_link_in_site_header:
        problems.append("no link to / inside .site-header")
    if scan.new_headers:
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


OLD = '<div class="site-header"><a href="/">Home</a></div>'
NEW = '<div class="site" data-current="/cubes"></div>'
NEW_ASSETS = '<link rel="stylesheet" href="/static/components.css"><script src="/static/components.js"></script>'


@pytest.mark.parametrize("markup", [OLD, NEW_ASSETS + NEW], ids=["today", "new"])
def test_one_shared_header_alone_passes(markup):
    assert _header_problems(markup) == []


@pytest.mark.parametrize("markup", [
    "<main></main>",
    NEW_ASSETS + OLD + NEW,
    NEW_ASSETS + NEW + NEW,
    OLD + OLD,
    NEW_ASSETS + '<div class="site"><a href="/decks">Decks</a></div>',
    NEW,
], ids=["neither", "both", "two-new", "two-old", "own-links", "no-assets"])
def test_anything_else_fails(markup):
    assert _header_problems(markup)


def test_every_sample_url_is_under_a_parametrized_route():
    """A sample for a route that is not there is never visited, so it would pass unseen."""
    assert set(SAMPLES) == {r.path for r in PAGE_ROUTES if r.parametrized}


def test_no_stylesheet_styles_a_bare_header():
    for css in STATIC.glob("*.css"):
        rules = re.sub(r"/\*.*?\*/", "", css.read_text(), flags=re.S)
        assert not re.search(r"(^|[\s,}{])header\s*[{,]", rules), css.name


def test_every_site_header_carries_one_link_set(server):
    sets = set()
    for path in PATHS:
        _, html = _get(server, path)
        if re.search(r'class="site"', html):
            continue  # its links are components.js's: an empty .site is all a page may write
        block = re.search(r'<div class="site-header">(.*?)</div>', html, re.S).group(1)
        sets.add(tuple(re.findall(r'<a href="([^"]+)"', block)))
    assert len(sets) <= 1, sets  # none once the last page has moved to `.site`
    for links in sets:
        assert {"/boxes", "/cubes", "/orders", "/sets"} <= set(links)


def test_every_page_reaches_the_site_header_rules(server):
    """Markup alone proves nothing: the rules must be linked, and an @import
    counts only when it is the first rule of the stylesheet."""
    shared = re.sub(r"/\*.*?\*/", "", (STATIC / "shared.css").read_text(), flags=re.S).strip()
    assert shared.startswith('@import url("/static/site-header.css");')
    for path in PATHS:
        _, html = _get(server, path)
        if re.search(r'class="site"', html):
            continue  # _header_problems holds it to components.css
        assert re.search(r'href="/static/(site-header|shared)(\.[0-9a-f]+)?\.css"', html), path


def test_home_opens_with_the_new_site_header_and_no_page_header(server):
    """Home draws no page header: the shared site header is the only bar it has."""
    _, html = _get(server, "/")
    scan = _Scan()
    scan.feed(html)
    assert (scan.new_headers, scan.site_headers) == (1, 0)
    assert not _header_problems(html)
    assert not re.search(r'class="(?:[^"]* )?phead(?: [^"]*)?"', html)
    assert not re.search(r"<button[^>]*>\s*⋯", html)
    for asset, suffix in [("tokens", "css"), ("components", "css"), ("theme", "js")]:
        assert re.search(rf'="/static/{asset}(\.[0-9a-f]+)?\.{suffix}"', html), asset
    # The `.site` is empty markup; the link to / is the one components.js writes into it.
    assert '<a class="brand" href="/">' in (STATIC / "components.js").read_text()
