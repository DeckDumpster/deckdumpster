"""The first-login page: who is sent to it, when it counts as shown, and the name it takes."""

import pytest
from playwright.sync_api import expect, sync_playwright
from starlette.testclient import TestClient

from mtg_collector import access
from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db import registry
from mtg_collector.tenancy import MultiTenantResolver
from tests.live_server import serving_app
from tests.test_access_identity import _token, _verifier
from tests.test_page_header import STATIC, _header_problems

ALICE, BOBBY = "a@x.org", "b@x.org"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    monkeypatch.setattr(cps, "_shared_db_path", None)
    reg = registry.open_registry()
    for email in (ALICE, BOBBY):
        registry.create_tenant(reg, email)
    reg.close()
    return create_app(None, STATIC, str(tmp_path / "legacy.sqlite"),
                      resolver=MultiTenantResolver(_verifier()), multi=True)


def _as(email):
    return {access.HEADER: _token(email)}


@pytest.fixture
def client(app):
    return TestClient(app, follow_redirects=False)


def _sent_to(client, path, email=ALICE):
    r = client.get(path, headers=_as(email))
    return r.headers["location"] if r.status_code == 302 else None


def test_every_page_leads_an_account_to_the_first_login_page_until_it_was_shown(client):
    for path in ("/", "/collection", "/decks/1", "/card/fdn/1"):
        assert _sent_to(client, path) == "/welcome", path
    assert _sent_to(client, "/welcome") is None
    # Fetching it is not showing it: the page says when it has become visible.
    assert _sent_to(client, "/") == "/welcome"
    client.put("/api/settings", json={"first_login_shown": "1"}, headers=_as(ALICE))
    assert _sent_to(client, "/decks/1") is None
    assert _sent_to(client, "/welcome") == "/"
    assert _sent_to(client, "/", BOBBY) == "/welcome"


def test_the_name_is_read_and_written_over_the_api(client):
    def put(email, name):
        return client.put("/api/name", json={"name": name}, headers=_as(email))

    assert put(ALICE, "Ryan").json() == {"accounts": True, "name": "Ryan"}
    assert client.get("/api/name", headers=_as(ALICE)).json()["name"] == "Ryan"
    assert put(BOBBY, "ryan").status_code == 409
    assert put(BOBBY, "x").status_code == 400
    assert put(BOBBY, None).status_code == 400
    assert put(ALICE, "").json()["name"] is None


def test_a_site_without_accounts_has_neither_the_page_nor_names(tmp_path, monkeypatch):
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    client = TestClient(create_app(None, STATIC, str(tmp_path / "c.sqlite")), follow_redirects=False)
    assert client.get("/welcome").headers["location"] == "/"
    assert client.get("/").status_code == 200
    assert client.get("/api/name").json() == {"accounts": False, "name": None}
    assert client.put("/api/name", json={"name": "Ryan"}).status_code == 404


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def visit(browser, app):
    contexts = []
    with serving_app(app) as server:
        def open_page(path, script=None):
            context = browser.new_context(
                base_url="http://%s:%d" % server.server_address,
                viewport={"width": 390, "height": 844}, extra_http_headers=_as(ALICE))
            contexts.append(context)
            if script:
                context.add_init_script(script)
            page = context.new_page()
            page.route("https://**", lambda route: route.abort())
            page.goto(path)
            return page

        yield open_page
        for context in contexts:
            context.close()


def test_the_page_fits_a_phone_and_takes_a_name_on_the_way_to_the_collection(visit, client):
    registry_conn = registry.open_registry()
    registry.set_name(registry_conn, registry.resolve_identity(registry_conn, BOBBY), "Thaen")
    registry_conn.close()

    assert _header_problems(client.get("/welcome", headers=_as(ALICE)).text) == []
    page = visit("/")
    page.wait_for_url("**/welcome")
    expect(page.locator(".site .brand span")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    page.get_by_label("Your name").fill("thaen")
    page.get_by_role("button", name="Go to my collection").click()
    expect(page.locator(".toast-host")).to_contain_text("taken")
    assert page.url.endswith("/welcome")

    page.get_by_label("Your name").fill("Ryan")
    page.get_by_role("button", name="Go to my collection").click()
    page.wait_for_url("**/collection")
    assert client.get("/api/name", headers=_as(ALICE)).json()["name"] == "Ryan"


def test_the_name_may_be_skipped_and_import_opens_the_card_list(visit, client):
    page = visit("/")
    page.get_by_role("button", name="Import a card list").click()
    page.wait_for_url("**/import?k=list")
    assert client.get("/api/name", headers=_as(ALICE)).json()["name"] is None


def test_it_counts_as_shown_only_once_it_is_visible(visit, client):
    page = visit("/welcome", script="""
        window.seen = 'hidden';
        Object.defineProperty(document, 'visibilityState', { get: () => window.seen });""")
    page.wait_for_load_state("networkidle")
    assert _sent_to(client, "/") == "/welcome"
    with page.expect_response("**/api/settings"):
        page.evaluate("window.seen = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")
    assert _sent_to(client, "/") is None


def test_a_mark_that_could_not_be_kept_is_said_and_tried_again(visit, client):
    page = visit("/welcome", script="""
        const real = window.fetch;
        let failed = false;
        window.fetch = (url, options) => {
          if (url !== '/api/settings' || failed) return real(url, options);
          failed = true;
          return Promise.resolve(new Response('', { status: 500 }));
        };""")
    expect(page.locator(".toast-host")).to_contain_text("could not be saved")
    assert _sent_to(client, "/") == "/welcome"
    page.get_by_role("button", name="Go to my collection").click()
    page.wait_for_url("**/collection")


def test_settings_on_the_home_page_change_and_clear_the_name(visit, client):
    client.put("/api/settings", json={"first_login_shown": "1"}, headers=_as(ALICE))
    page = visit("/")
    field = page.get_by_label("Your name")
    for before, name, kept in (("", "Ryan", "Ryan"), ("Ryan", "", None)):
        # Loaded afresh, so that nothing of the last save can still write to the field.
        page.reload()
        expect(field).to_have_value(before)
        with page.expect_response(lambda r: r.request.method == "PUT"):
            field.fill(name)
            page.locator("#name-form button").click()
        assert client.get("/api/name", headers=_as(ALICE)).json()["name"] == kept
