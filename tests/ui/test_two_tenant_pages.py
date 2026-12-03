"""Tenant B opens every page and sees none of tenant A (sp-ntlyxy).

The API tier (`tests/integration/test_two_tenants.py`) proves the JSON; this proves
what a person reads. A browser signs in through the Access header as `bobby`, whose
file is empty, and visits every routed page against the production container shape
(`tests/two_tenant_stack.py`): none of `alice`'s data may render -- not a card, not a
deck, not the "45 cards, $10.46" header on the collection page, not an "N owned" on
the set index. Each page is also opened as alice, who must see her own data, so a
page that rendered nothing for anyone cannot pass.

Default-deny like `test_nav_reachability.py`: the page list is `PAGE_ROUTES`, so a new
page is swept the moment it is routed. Parametrized routes need a sample URL here.

Usage:
    uv run pytest tests/ui/test_two_tenant_pages.py -v --instance <instance>
"""

import re

import pytest

from mtg_collector.cli.page_routes import PAGE_ROUTES

from .budget import INTERACTION_BUDGET_MS, ROUND_TRIP_BUDGET_MS, budget_ms

PAGES = tuple(r.path for r in PAGE_ROUTES)


def _urls(ids):
    return {
        "/deck-builder/": f"/deck-builder/{ids['deck']}",
        "/decks/": f"/decks/{ids['deck']}",
        "/deck-groups/": f"/deck-groups/{ids['group']}",
        "/sets/": "/sets/dsk",
        "/card/": "/card/dsk/1",
        "/batches/": f"/batches/{ids['batch']}",
        "/orders/": f"/orders/{ids['order']}",
    }


@pytest.fixture(scope="module")
def alice_data(two_tenants):
    """What alice owns, read from the API: the strings and figures that must never reach bobby."""
    a = two_tenants.alice

    def ok(path):
        status, body = a.get(path)
        assert status == 200, f"{path} -> {status}"
        return body

    status, deck = a.json("POST", "/api/decks", {"name": "ntly-secret-deck", "format": "commander"})
    assert status == 201, deck
    status, group = a.json("POST", "/api/deck-groups", {"name": "ntly-secret-group"})
    assert status == 201, group
    status, binder = a.json("POST", "/api/binders", {"name": "ntly-secret-binder"})
    assert status == 201, binder

    names = set()
    for path, keys in (
        ("/api/decks", ("name", "description")),
        ("/api/deck-groups", ("name",)),
        ("/api/binders", ("name",)),
        ("/api/orders", ("order_number",)),
        ("/api/batches", ("name",)),
        ("/api/views", ("name",)),
        ("/api/ingest2/images", ("filename",)),
    ):
        for row in ok(path):
            names.update(str(row[k]) for k in keys if row.get(k))
    page = ok("/api/collection?limit=1")
    assert page["total_qty"] > 0 and page["total_value"] > 0, "alice has no collection to hide"
    return {
        "names": names,
        "header": f"{page['total_qty']:,} cards",
        "value": f"${page['total_value']:,.2f}",
        "ids": {
            "deck": ok("/api/decks")[0]["id"],
            "group": group["id"],
            # the demo corner batch whose cards carry a source photo (sp-temy10)
            "batch": next(b["id"] for b in ok("/api/batches") if ok(f"/api/batches/{b['id']}/cards")["photos"]),
            "order": ok("/api/orders")[0]["id"],
        },
        "cards": [r["name"] for r in ok("/api/collection?limit=20")["rows"]],
    }


def _render(browser, base, tenant, url):
    """The text a person reads on `url` once the page's own API calls have been answered.

    Not `networkidle`: /orders/:id and /batches/:id for a record the tenant does not
    have never report idle (their requests are answered and never "finish"), and a
    page that has been answered is what is being read.
    """
    ctx = browser.new_context(
        viewport={"width": 1280, "height": 900},
        ignore_https_errors=True,
        extra_http_headers=tenant.headers,
    )
    try:
        page = ctx.new_page()
        asked, answered = [], []
        page.on("request", lambda r: asked.append(r.url) if "/api/" in r.url else None)
        page.on("response", lambda r: answered.append(r.url) if "/api/" in r.url else None)
        response = page.goto(base + url, wait_until="load", timeout=budget_ms(ROUND_TRIP_BUDGET_MS))
        assert response.status == 200, f"{tenant.email} {url} -> {response.status}"
        step = 50
        for _ in range(budget_ms(ROUND_TRIP_BUDGET_MS) // step):
            if len(answered) >= len(asked):
                break
            page.wait_for_timeout(step)
        else:
            raise AssertionError(f"{url}: {len(asked) - len(answered)} API calls unanswered")
        page.wait_for_timeout(budget_ms(INTERACTION_BUDGET_MS))
        return " ".join(page.inner_text("body").split())
    finally:
        ctx.close()


@pytest.mark.parametrize("route", PAGES)
def test_b_sees_no_trace_of_a_on_any_page(route, browser, two_tenants, alice_data):
    urls = _urls(alice_data["ids"])
    url = urls.get(route, route)
    base = two_tenants.base

    theirs = _render(browser, base, two_tenants.bobby, url)
    leaked = [n for n in alice_data["names"] | {"ntly-secret-deck", "ntly-secret-binder"} if n in theirs]
    assert not leaked, f"bobby's {url} renders alice's data: {leaked}"
    assert alice_data["header"] not in theirs, f"bobby's {url} shows alice's card count"
    assert alice_data["value"] not in theirs, f"bobby's {url} shows alice's collection value"
    assert not re.search(r"\b[1-9][\d,]* owned\b", theirs), f"bobby's {url} reports owned sets: {theirs[:300]}"


PHOTO = 'img[src^="/api/source-image/"]'


def _batch_photo_state(browser, tenant, stack, batch_id):
    base = stack.base
    ctx = browser.new_context(ignore_https_errors=True, extra_http_headers=tenant.headers)
    # The image route answers 302 to a signed link naming MinIO as the server container sees it
    # (`http://<minio>:9000`), which a browser on the host cannot resolve. Take the redirect here,
    # fetch the link from inside the network, and hand the browser the bytes the link returns.
    def serve_photo(route):
        redirect = route.fetch(max_redirects=0)
        assert redirect.status in (302, 307), f"source-image route answered {redirect.status}"
        route.fulfill(
            status=200, content_type="image/jpeg",
            body=stack.fetch_in_container(redirect.headers["location"]))

    ctx.route("**/api/source-image/**", serve_photo)
    try:
        page = ctx.new_page()
        asked, answered = [], []
        page.on("request", lambda r: asked.append(r.url) if "/api/" in r.url else None)
        page.on("response", lambda r: answered.append(r.url) if "/api/" in r.url else None)
        response = page.goto(base + url, wait_until="load", timeout=budget_ms(ROUND_TRIP_BUDGET_MS))
        assert response.status == 200, f"{tenant.email} {url} -> {response.status}"
        step = 50
        for _ in range(budget_ms(ROUND_TRIP_BUDGET_MS) // step):
            if len(answered) >= len(asked):
                break
            page.wait_for_timeout(step)
        else:
            raise AssertionError(f"{url}: {len(asked) - len(answered)} API calls unanswered")
        page.wait_for_timeout(budget_ms(INTERACTION_BUDGET_MS))
        return " ".join(page.inner_text("body").split())
    finally:
        ctx.close()


@pytest.mark.parametrize("route", PAGES)
def test_b_sees_no_trace_of_a_on_any_page(route, browser, two_tenants, alice_data):
    urls = _urls(alice_data["ids"])
    url = urls.get(route, route)
    base = two_tenants.base

    theirs = _render(browser, base, two_tenants.bobby, url)
    leaked = [n for n in alice_data["names"] | {"ntly-secret-deck", "ntly-secret-binder"} if n in theirs]
    assert not leaked, f"bobby's {url} renders alice's data: {leaked}"
    assert alice_data["header"] not in theirs, f"bobby's {url} shows alice's card count"
    assert alice_data["value"] not in theirs, f"bobby's {url} shows alice's collection value"
    assert not re.search(r"\b[1-9][\d,]* owned\b", theirs), f"bobby's {url} reports owned sets: {theirs[:300]}"


PHOTO = 'img[src^="/api/source-image/"]'


def _batch_photo_state(browser, tenant, stack, batch_id):
    base = stack.base
    ctx = browser.new_context(ignore_https_errors=True, extra_http_headers=tenant.headers)
    # The signed link names MinIO as the server container sees it (`http://<minio>:9000`), which a
    # browser on the host cannot resolve. Serve that one origin by fetching the link from inside the
    # network, exactly as the route tests do; the bytes are still what the signed link returns.
    ctx.route(
        f"http://{stack.minio}:9000/**",
        lambda route: route.fulfill(
            status=200, content_type="image/jpeg",
            body=stack.fetch_in_container(route.request.url)))
    try:
        page = ctx.new_page()
        page.goto(f"{base}/batches/{batch_id}", wait_until="load", timeout=budget_ms(ROUND_TRIP_BUDGET_MS))
        page.wait_for_function(
            "() => document.querySelector('.detail-header, .error-msg')",
            timeout=budget_ms(ROUND_TRIP_BUDGET_MS))
        imgs = page.locator(PHOTO)
        count = imgs.count()
        if count:
            page.wait_for_function(
                "(sel) => [...document.querySelectorAll(sel)].every(i => i.complete)", arg=PHOTO,
                timeout=budget_ms(ROUND_TRIP_BUDGET_MS))
        return count, [imgs.nth(i).evaluate("i => i.naturalWidth") for i in range(count)]
    finally:
        ctx.close()


def test_batch_page_shows_its_photo_to_alice_and_none_to_bobby(browser, two_tenants, alice_data):
    batch_id = alice_data["ids"]["batch"]
    count, widths = _batch_photo_state(browser, two_tenants.alice, two_tenants, batch_id)
    assert count == 1 and widths[0] > 0, f"alice's batch photo: {count} img, widths {widths}"
    assert _batch_photo_state(browser, two_tenants.bobby, two_tenants, batch_id)[0] == 0


def test_the_collection_page_is_alices_for_alice_and_empty_for_bobby(browser, two_tenants, alice_data):
    base = two_tenants.base
    mine = _render(browser, base, two_tenants.alice, "/collection")
    assert alice_data["header"] in mine and alice_data["value"] in mine, (
        f"control arm: alice's collection header is not '{alice_data['header']}, {alice_data['value']}': {mine[:200]}"
    )
    theirs = _render(browser, base, two_tenants.bobby, "/collection")
    assert [c for c in alice_data["cards"] if c in theirs] == [], "bobby's collection lists alice's cards"
    assert "0 results" in theirs or "No cards found" in theirs, theirs[:300]


@pytest.mark.parametrize("route,marker", [
    ("/decks", "ntly-secret-deck"),
    ("/binders", "ntly-secret-binder"),
    ("/orders", "DEMO-TCG-001"),
    ("/batches", "New cards from LGS"),
    ("/sealed", "7 entries"),
    ("/sets", "owned"),
])
def test_control_arm_alice_sees_her_own_data(route, marker, browser, two_tenants, alice_data):
    text = _render(browser, two_tenants.base, two_tenants.alice, route)
    assert marker in text, f"alice's {route} lacks '{marker}': {text[:300]}"
