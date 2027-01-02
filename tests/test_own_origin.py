"""A change let in by a cookie or an Access token must come from the site's own pages.

In-process over the real front door with two tenants, then once in a real browser.
Every refusal has its control arm: the same request from the site's own origin works.
"""

import dataclasses
import sqlite3
from contextlib import closing

import pytest
from playwright.sync_api import expect, sync_playwright
from starlette.testclient import TestClient

from mtg_collector import access, oidc
from mtg_collector.asgi_app import create_app
from mtg_collector.db import registry
from mtg_collector.db.connection import open_connection
from mtg_collector.db.schema import init_db
from mtg_collector.table_access import TABLE_WRITE_PATH
from mtg_collector.tenancy import MultiTenantResolver
from tests.fake_oidc import FakeProvider
from tests.live_server import serving_app
from tests.test_access_identity import _token, _verifier
from tests.test_isolation_gate import STATIC, _declared_routes
from tests.test_oidc_signin import GROUP, env_for, sign_in

OWN = "https://magic.test"
ELSEWHERE = (
    {"Origin": "https://sibling.magic.test"},
    {"Origin": "https://evil.example"},
    {"Origin": "http://magic.test"},
    {"Origin": "null"},
    {},
    {"Sec-Fetch-Site": "same-site"},
    # Origin decides, and the request's own Host does not say what the site is.
    {"Origin": "https://evil.example", "Sec-Fetch-Site": "same-origin"},
    {"Origin": "https://evil.example", "Host": "evil.example"},
)
CHANGING = ("POST", "PUT", "PATCH", "DELETE")


@pytest.fixture
def provider():
    with FakeProvider() as p:
        yield p


@pytest.fixture
def site(tmp_path, monkeypatch, provider):
    """Two tenants, with sign-in and Access both on."""
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    with closing(registry.open_registry()) as reg:
        for email in ("me@example.org", "b@x.org"):
            registry.create_tenant(reg, email)
    handler = oidc.Oidc(oidc.load_config(env_for(provider)))
    app = create_app(None, STATIC, str(tmp_path / "legacy.sqlite"),
                     resolver=MultiTenantResolver(_verifier(), oidc=handler),
                     multi=True, oidc=handler)
    return TestClient(app, base_url=OWN, follow_redirects=False)


def _databases(home):
    """Everything in every database file under ``home``."""
    found = {}
    for path in sorted(home.rglob("*.sqlite")):
        with closing(sqlite3.connect(path)) as conn:
            found[str(path)] = list(conn.iterdump())
    return found


def _session(client, provider):
    assert sign_in(client, provider, [GROUP]).status_code == 303
    cookie = client.cookies.get(oidc.SESSION_COOKIE)
    client.cookies.clear()
    return {"Cookie": f"{oidc.SESSION_COOKIE}={cookie}"}


def _credentials(client, provider):
    session = _session(client, provider)
    token = _token("b@x.org")
    return (
        session,
        {access.HEADER: token},
        {"Cookie": f"{access.COOKIE}={token}"},
        {**session, access.HEADER: token},
        {"Cookie": f"{session['Cookie']}; {access.COOKIE}={token}"},
    )


def test_a_change_from_elsewhere_is_refused_on_every_route(site, provider, tmp_path):
    credentials = _credentials(site, provider)
    # The table's writing routes never accept cookies or Access tokens (404 without the
    # table key, 401 with it), so they are not CSRF-gated cookie routes.
    routes = [r for r in _declared_routes(site.app)
              if r not in oidc.PUBLIC_PATHS and not TABLE_WRITE_PATH.fullmatch(r)]
    assert len(routes) > 90  # positive control: the extraction found the surface
    # Each tenant has a database with something to lose before the snapshot.
    for who in credentials[:2]:
        made = site.post("/api/binders", json={"name": "kept"}, headers={**who, "Origin": OWN})
        assert made.status_code == 201, made.text
    before = _databases(tmp_path)
    assert before
    for who in credentials:
        for where in ELSEWHERE:
            for method in CHANGING:
                for route in routes:
                    r = site.request(method, route, json={"name": "forged"},
                                     headers={**who, **where})
                    assert r.status_code == 403, f"{method} {route} {where} -> {r.status_code}"
                    assert "own pages" in r.json()["error"]
    assert _databases(tmp_path) == before


@pytest.mark.parametrize("where", [{"Origin": OWN}, {"Sec-Fetch-Site": "same-origin"}])
def test_a_change_from_the_sites_own_origin_works(site, provider, tmp_path, where):
    for i, who in enumerate(_credentials(site, provider)):
        before = _databases(tmp_path)
        made = site.post("/api/binders", json={"name": f"b{i}"}, headers={**who, **where})
        assert made.status_code == 201, made.text
        assert _databases(tmp_path) != before


def test_reading_needs_no_origin(site, provider):
    for who in _credentials(site, provider):
        assert site.get("/api/binders", headers=who).status_code == 200


# --- in a browser ---------------------------------------------------------------

def test_a_signed_in_persons_change_from_a_page_is_saved(tmp_path, monkeypatch, provider):
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    db = str(tmp_path / "c.sqlite")
    with closing(open_connection(db)) as conn:
        init_db(conn)
    provider.person = {"sub": "u1", "email": "me@example.org", "groups": [GROUP]}
    handler = oidc.Oidc(oidc.load_config(env_for(provider)))
    with serving_app(create_app(None, STATIC, db, oidc=handler)) as server, sync_playwright() as pw:
        origin = "http://%s:%d" % server.server_address
        # The site's address is known only once the server is listening.
        handler.cfg = dataclasses.replace(handler.cfg, redirect_url=f"{origin}/auth/callback")
        browser = pw.chromium.launch()
        page = browser.new_page(base_url=origin)
        page.route("https://**", lambda route: route.abort())
        page.goto("/auth/login?return_to=/binders")
        page.locator('.phead button:has-text("New binder")').click()
        page.locator(".sheet form input").first.fill("From the page")
        with page.expect_response(lambda r: r.request.method == "POST") as posted:
            page.locator(".sheet .foot button").last.click()
        assert posted.value.status == 201, posted.value.text()
        expect(page.get_by_text("From the page").first).to_be_visible()
        browser.close()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT name FROM binders").fetchall() == [("From the page",)]
