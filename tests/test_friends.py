"""Friends: invite, ask, allow and switch off, over the routes and the pages."""

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright
from starlette.testclient import TestClient

from mtg_collector import access, oidc
from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db import registry, sharing
from mtg_collector.services import friends
from mtg_collector.tenancy import MultiTenantResolver, paths
from tests.fake_oidc import FakeProvider
from tests.live_server import serving_app
from tests.test_access_identity import _token, _verifier
from tests.test_oidc_signin import env_for
from tests.test_page_header import STATIC

# Purging lists the tenant's S3 objects; these tests are not about images.
pytestmark = pytest.mark.usefixtures("empty_image_store")

RYAN, THAEN, NOBODY = "ryan@x.org", "thaen@x.org", "nobody@x.org"

SIGNED_OUT = ("You have been invited to deckdumpster. Sign in, or ask the person who sent "
              "this for an account.")
BROKEN = "This link does not work. Ask the person who sent it for a new one."


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    monkeypatch.setenv("MTGC_SHARING", "1")
    monkeypatch.delenv("MTGC_MCP_RESOURCE", raising=False)
    monkeypatch.setattr(cps, "_shared_db_path", None)
    reg = registry.open_registry()
    for email in (RYAN, THAEN):
        registry.create_tenant(reg, email)
    reg.close()
    return create_app(None, STATIC, str(tmp_path / "legacy.sqlite"),
                      resolver=MultiTenantResolver(_verifier()), multi=True)


class Person:
    def __init__(self, client, email, name=None):
        self.client, self.email = client, email
        self.headers = {access.HEADER: _token(email)} if email else {}
        reg = registry.open_registry()
        self.id = registry.resolve_identity(reg, email) if email else None
        if name:
            registry.set_name(reg, self.id, name)
        reg.close()
        if self.id:
            self.send("PUT", "/api/settings", {"first_login_shown": "1"})

    def send(self, method, url, body=None, status=200):
        r = self.client.request(method, url, json=body, headers=self.headers)
        assert r.status_code == status, f"{method} {url} -> {r.status_code} {r.text}"
        return r.json()

    def link(self):
        return self.send("POST", "/api/friends/link")["token"]

    def opens(self, token):
        """(state, the words) the invite page holds for this person."""
        r = self.client.get(f"/invite/{token}", headers=self.headers)
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "private, no-store"
        view = json.loads(re.search(r"const VIEW = (.*);\n", r.text)[1])
        return view["state"], view["message"]

    def asks(self, token, share_back=False):
        return self.send("POST", "/api/friends/ask", {"token": token, "share_back": share_back})

    def friends(self):
        return self.send("GET", "/api/friends")

    def waiting(self):
        """What the header of a page says of requests, or None with no Friends link."""
        found = re.search(r'class="site" data-friends="(\d+)"', self.client.get(
            "/collection", headers=self.headers).text)
        return found and int(found[1])


@pytest.fixture
def client(app):
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def ryan(client):
    return Person(client, RYAN, "Ryan")


@pytest.fixture
def thaen(client):
    return Person(client, THAEN, "Thaen")


def test_a_stranger_asks_is_allowed_is_switched_off_and_is_removed(ryan, thaen):
    token = ryan.link()
    assert ryan.link() == token
    assert not friends.may_see(thaen.id, ryan.id)
    assert thaen.opens(token) == ("ask", None)

    assert thaen.asks(token)["message"] == (
        "You have asked Ryan. The cards appear in Friends once Ryan allows it.")
    assert ryan.waiting() == 1 and thaen.waiting() == 0
    assert ryan.friends()["requests"] == [
        {"id": thaen.id, "name": "Thaen", "email": THAEN, "you_see": False}]
    assert not friends.may_see(thaen.id, ryan.id)

    ryan.send("POST", f"/api/friends/{thaen.id}/allow")
    assert friends.may_see(thaen.id, ryan.id)
    assert not friends.may_see(ryan.id, thaen.id)
    assert thaen.opens(token) == ("friend", "You already see Ryan's cards.")
    assert ryan.friends() == {"name": "Ryan", "requests": [], "friends": [
        {"id": thaen.id, "name": "Thaen", "you_see": False, "sees_yours": True, "asked": False}]}

    # Switched off, and still listed, so that the switch can be turned back.
    ryan.send("PUT", f"/api/friends/{thaen.id}", {"sees_yours": False})
    assert not friends.may_see(thaen.id, ryan.id)
    assert thaen.opens(token)[0] == "ask"
    assert [p["sees_yours"] for p in ryan.friends()["friends"]] == [False]
    ryan.send("PUT", f"/api/friends/{thaen.id}", {"sees_yours": True})
    assert friends.may_see(thaen.id, ryan.id)

    ryan.send("DELETE", f"/api/friends/{thaen.id}")
    assert not friends.may_see(thaen.id, ryan.id)
    assert ryan.friends()["friends"] == thaen.friends()["friends"] == []
    assert thaen.opens(token)[0] == "ask"


def test_sharing_back_starts_at_once_and_remove_ends_it_both_ways(ryan, thaen):
    thaen.asks(ryan.link(), share_back=True)
    assert friends.may_see(ryan.id, thaen.id)
    assert not friends.may_see(thaen.id, ryan.id)
    assert ryan.friends()["requests"][0]["you_see"]
    assert [(p["name"], p["you_see"], p["sees_yours"]) for p in ryan.friends()["friends"]] == [
        ("Thaen", True, False)]
    ryan.send("POST", f"/api/friends/{thaen.id}/ignore")
    assert friends.may_see(ryan.id, thaen.id)
    ryan.send("DELETE", f"/api/friends/{thaen.id}")
    assert not friends.may_see(ryan.id, thaen.id)


@pytest.mark.parametrize("share_back", [True, False])
def test_sharing_back_answers_the_request_waiting_the_other_way(ryan, thaen, share_back):
    ryan.asks(thaen.link())
    thaen.asks(ryan.link(), share_back=share_back)
    assert friends.may_see(ryan.id, thaen.id) == share_back
    assert [r["id"] for r in thaen.friends()["requests"]] == ([] if share_back else [ryan.id])
    assert thaen.waiting() == (0 if share_back else 1)
    assert [r["id"] for r in ryan.friends()["requests"]] == [thaen.id]


def test_ask_to_see_theirs_is_a_request_like_any_other(ryan, thaen):
    thaen.asks(ryan.link(), share_back=True)
    ryan.send("POST", "/api/friends/ask", {"id": thaen.id})
    assert ryan.friends()["friends"][0]["you_see"]
    thaen.send("POST", "/api/friends/ask", {"id": ryan.id})
    thaen.send("PUT", f"/api/friends/{ryan.id}", {"sees_yours": False})
    ryan.send("POST", "/api/friends/ask", {"id": thaen.id})
    assert ryan.friends()["friends"][0]["asked"]
    assert [r["id"] for r in thaen.friends()["requests"]] == [ryan.id]
    # Someone who is in nobody's list can only be asked through their link.
    ryan.send("DELETE", f"/api/friends/{thaen.id}")
    ryan.send("POST", "/api/friends/ask", {"id": thaen.id}, status=404)


def test_an_ignored_asker_is_told_nothing_and_may_ask_once_more_after_30_days(
        ryan, thaen, monkeypatch):
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(friends, "_now", lambda: now)
    token = ryan.link()
    thaen.asks(token)
    asked = thaen.opens(token)
    ryan.send("POST", f"/api/friends/{thaen.id}/ignore")
    assert thaen.opens(token) == asked
    # Asking again, and Remove, change nothing while the Ignore stands.
    thaen.asks(token, share_back=True)
    assert ryan.friends()["requests"] == [] and not friends.may_see(ryan.id, thaen.id)
    thaen.send("PUT", "/api/name", {"name": "Thaen2"})

    now += timedelta(days=29)
    assert thaen.opens(token)[0] == "asked"
    now += timedelta(days=1)
    assert thaen.opens(token)[0] == "ask"
    thaen.asks(token)
    ryan.send("POST", f"/api/friends/{thaen.id}/ignore")
    now += timedelta(days=365)
    assert thaen.opens(token) == ("asked", asked[1])


def test_the_link_says_what_fits_whoever_opens_it(client, ryan, thaen, monkeypatch):
    token = ryan.link()
    assert ryan.opens(token) == (
        "you", "This is your own invite link. Post it where your friends will see it.")
    signed_out = Person(client, None)
    assert signed_out.opens(token) == ("signed_out", SIGNED_OUT)
    no_account = Person(client, None)
    no_account.headers = {access.HEADER: _token(NOBODY)}
    assert no_account.opens(token) == (
        "no_account",
        "Ryan invited you to deckdumpster. You need an account first; ask Ryan for one.")
    assert thaen.opens("never-made") == ("broken", BROKEN)

    new = ryan.send("POST", "/api/friends/link/replace")["token"]
    replaced = ("replaced", "This link has been replaced. Ask Ryan for the new one.")
    assert thaen.opens(token) == no_account.opens(token) == replaced
    assert signed_out.opens(token) == ("signed_out", SIGNED_OUT)
    assert thaen.opens(new)[0] == "ask"

    monkeypatch.delenv("MTGC_SHARING")
    for person in (ryan, thaen, signed_out, no_account):
        assert person.opens(new) == ("off", "Sharing is turned off at the moment.")


def test_the_signed_out_page_names_nobody_looks_nothing_up_and_needs_no_static(
        client, ryan, monkeypatch):
    token = ryan.link()
    reads = []
    monkeypatch.setattr(sharing, "open_sharing", lambda: reads.append("sharing"))
    monkeypatch.setattr(registry, "open_registry", lambda *a, **k: reads.append("registry"))
    pages = [client.get(f"/invite/{t}").text for t in (token, "never-made")]
    assert reads == [] and pages[0] == pages[1] and "Ryan" not in pages[0]
    assert not re.search(r'<(script|link rel="stylesheet")[^>]+/static/', pages[0])
    # Only the link itself is open: not what is beside it, and not another method.
    assert client.get("/static/components.js").status_code == 401
    assert client.get("/invite/").status_code == 401
    assert client.post(f"/invite/{token}").status_code == 401


def test_a_name_is_asked_for_before_inviting_or_asking(client, ryan):
    nameless = Person(client, THAEN)
    for url, body in (("/api/friends/link", None),
                      ("/api/friends/ask", {"token": ryan.link()})):
        assert nameless.send("POST", url, body, status=409)["need_name"]
    assert ryan.friends()["requests"] == []


def test_the_first_login_page_is_told_which_invite_it_was_reached_from(client, ryan):
    token = ryan.link()
    headers = {access.HEADER: _token(THAEN)}
    r = client.get(f"/invite/{token}", headers=headers)
    assert r.headers["location"] == f"/welcome?invite={token}"
    assert client.get("/friends", headers=headers).headers["location"] == "/welcome"


@pytest.mark.parametrize("closing", ["detach", "purge"])
def test_a_closed_account_shares_nothing_and_comes_back_with_nothing(ryan, thaen, closing):
    token, theirs = ryan.link(), thaen.link()
    thaen.asks(token, share_back=True)
    ryan.send("POST", f"/api/friends/{thaen.id}/allow")
    reg = registry.open_registry()
    registry.detach_tenant(reg, ryan.id)
    if closing == "purge":
        registry.purge_tenant(reg, ryan.id)

    assert not friends.may_see(thaen.id, ryan.id) and not friends.may_see(ryan.id, thaen.id)
    assert thaen.friends() == {"name": "Thaen", "requests": [], "friends": []}
    assert thaen.opens(token) == ("broken", BROKEN)
    assert thaen.opens(theirs)[0] == "you"
    with sharing.open_sharing() as rows:
        for table in ("invite", "permission", "request"):
            assert all(ryan.id not in tuple(r) for r in rows.execute(f"SELECT * FROM {table}"))

    if closing == "detach":
        registry.reattach_tenant(reg, ryan.id)
        assert not friends.may_see(thaen.id, ryan.id)
        assert ryan.friends()["friends"] == []
    reg.close()


def test_an_account_is_not_reported_deleted_while_anything_shared_names_it(ryan, monkeypatch):
    ryan.link()
    reg = registry.open_registry()
    registry.detach_tenant(reg, ryan.id)
    with sharing.open_sharing() as rows:
        rows.execute("INSERT INTO permission VALUES (?, 'x', 1, 'now')", (ryan.id,))
        # A row that will not go.
        rows.execute("CREATE TRIGGER kept BEFORE DELETE ON permission "
                     "BEGIN SELECT RAISE(IGNORE); END")
    with pytest.raises(RuntimeError, match="still named"):
        registry.purge_tenant(reg, ryan.id)
    assert paths.tenant_db_file(ryan.id).exists()
    assert registry.state(registry.find_unpurged(reg, ryan.id)) == "detached"
    reg.close()


def test_with_sharing_off_the_routes_refuse_and_nothing_is_lost(ryan, thaen, monkeypatch):
    thaen.asks(ryan.link())
    ryan.send("POST", f"/api/friends/{thaen.id}/allow")
    monkeypatch.delenv("MTGC_SHARING")
    assert not friends.may_see(thaen.id, ryan.id)
    for method, url in (("GET", "/api/friends"), ("POST", "/api/friends/link"),
                        ("GET", "/api/invite/x"), ("DELETE", f"/api/friends/{thaen.id}")):
        assert ryan.send(method, url, status=403)["error"] == "Sharing is turned off at the moment."
    assert ryan.waiting() is None
    monkeypatch.setenv("MTGC_SHARING", "1")
    assert friends.may_see(thaen.id, ryan.id)


def test_a_site_without_accounts_shares_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    monkeypatch.setenv("MTGC_SHARING", "1")
    client = TestClient(create_app(None, STATIC, str(tmp_path / "c.sqlite")))
    assert "data-friends=" not in client.get("/collection").text
    assert client.get("/api/friends").status_code == 403
    assert "Sharing is turned off" in client.get("/invite/x").text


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
        def open_page(path, email=None, width=390):
            context = browser.new_context(
                base_url="http://%s:%d" % server.server_address,
                viewport={"width": width, "height": 844},
                extra_http_headers={access.HEADER: _token(email)} if email else {})
            context.grant_permissions(["clipboard-read", "clipboard-write"])
            contexts.append(context)
            page = context.new_page()
            page.route("https://**", lambda route: route.abort())
            page.goto(path)
            return page

        yield open_page
        for context in contexts:
            context.close()


def _fits(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_invite_ask_allow_and_switch_off_from_the_pages_on_a_phone(visit, ryan, thaen):
    owner = visit("/friends", RYAN)
    with owner.expect_response("**/api/friends/link"):
        owner.reload()
    owner.get_by_role("button", name="Copy invite link").click()
    expect(owner.locator(".toast-host")).to_contain_text("Link copied")
    link = owner.evaluate("navigator.clipboard.readText()")

    asker = visit(link[link.index("/invite/"):], THAEN)
    expect(asker.get_by_role("heading")).to_have_text("Ask to see Ryan's cards")
    expect(asker.locator("main")).to_contain_text(THAEN)
    expect(asker.get_by_role("checkbox")).not_to_be_checked()
    assert _fits(asker)
    asker.get_by_role("button", name="Ask Ryan").click()
    expect(asker.locator("#words")).to_contain_text("You have asked Ryan.")

    owner.reload()
    expect(owner.locator("#requests")).to_contain_text(THAEN)
    expect(owner.locator(".tabs .dot")).to_be_visible()
    expect(owner.locator(".site .menu .dot")).to_be_visible()
    owner.get_by_role("button", name="Menu").click()
    expect(owner.get_by_role("menuitem", name="Friends").locator(".dot")).to_be_visible()
    owner.keyboard.press("Escape")
    assert _fits(owner)
    owner.get_by_role("button", name="Allow").click()
    switch = owner.get_by_role("switch", name="Thaen sees your cards")
    expect(switch).to_have_attribute("aria-checked", "true")
    expect(owner.locator(".dot:visible")).to_have_count(0)
    switch.click()
    expect(switch).to_have_attribute("aria-checked", "false")
    assert not friends.may_see(thaen.id, ryan.id)

    owner.get_by_role("button", name="More for Thaen").click()
    owner.get_by_role("menuitem", name="Remove").click()
    owner.get_by_role("button", name="Remove", exact=True).click()
    expect(owner.locator("#none")).to_be_visible()


def test_the_home_page_and_a_wide_header_link_friends_only_while_sharing(
        visit, ryan, monkeypatch):
    page = visit("/", RYAN, width=1280)
    expect(page.locator("a.lk[href='/friends']")).to_be_visible()
    expect(page.locator(".site nav a[href='/friends']")).to_be_visible()
    assert _fits(page)
    monkeypatch.delenv("MTGC_SHARING")
    page.reload()
    expect(page.locator("a[href='/friends']:visible")).to_have_count(0)


def test_someone_signed_out_reads_the_words_and_a_way_to_sign_in(visit, ryan):
    page = visit(f"/invite/{ryan.link()}")
    expect(page.locator("#words")).to_have_text(SIGNED_OUT)
    expect(page.locator(".site .brand")).to_be_visible()
    assert page.locator(".site button").count() == 0 and _fits(page)


def test_the_first_login_page_leads_back_to_the_invite(visit, ryan):
    token = ryan.link()
    page = visit(f"/invite/{token}", THAEN)
    page.get_by_label("Your name").fill("Thaen")
    page.get_by_role("button", name="Continue to Ryan's invite").click()
    page.wait_for_url(f"**/invite/{token}")
    expect(page.get_by_role("heading")).to_have_text("Ask to see Ryan's cards")


def test_a_sign_in_refused_for_its_group_reads_the_invites_words(app, ryan, tmp_path):
    token = ryan.link()
    with FakeProvider() as provider:
        handler = oidc.Oidc(oidc.load_config(env_for(provider)))
        signing_in = create_app(None, STATIC, str(tmp_path / "legacy.sqlite"),
                                resolver=MultiTenantResolver(_verifier(), oidc=handler),
                                multi=True, oidc=handler)
        client = TestClient(signing_in, base_url="https://magic.test", follow_redirects=False)
        assert SIGNED_OUT in client.get(f"/invite/{token}").text
        login = client.get(f"/auth/login?return_to=/invite/{token}")
        query = parse_qs(urlparse(login.headers["location"]).query)
        provider.grant("c1", sub="u1", email=NOBODY, groups=["others"], nonce=query["nonce"][0])
        refused = client.get("/auth/callback", params={"code": "c1", "state": query["state"][0]})
        assert refused.status_code == 403
        assert "You need an account first; ask Ryan for one." in refused.text
