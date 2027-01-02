"""``/draft`` in a real browser: signed out, signing in and saving, at desktop and phone size.

The real front door with sign-in, and a fake issuer.

To run: uv run pytest tests/test_draft_page.py -v
"""

import dataclasses
from contextlib import closing

import pytest
from playwright.sync_api import expect

from mtg_collector import oidc
from mtg_collector.asgi_app import create_app
from mtg_collector.db.connection import open_connection
from mtg_collector.db.schema import init_db
from tests.fake_oidc import FakeProvider
from tests.live_server import serving_app
from tests.test_deck_status_filter import World, browser  # noqa: F401 (fixture)
from tests.test_drafts import draft, link, player, stock
from tests.test_isolation_gate import STATIC
from tests.test_oidc_signin import GROUP, env_for

DESKTOP, PHONE = {"width": 1280, "height": 900}, {"width": 390, "height": 844}
FOUR = [player(0, "Ana"), player(1, "Bo"), player(2, "Cy"), player(3, "Di")]


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    monkeypatch.delenv("MTGC_DRAFTS", raising=False)
    db = str(tmp_path / "c.sqlite")
    with closing(open_connection(db)) as conn:
        init_db(conn)
        conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
        conn.commit()
    world = World.__new__(World)
    world.path, world.number = db, 0
    stock(world)
    with FakeProvider() as provider:
        provider.person = {"sub": "u1", "email": "me@example.org", "groups": [GROUP]}
        handler = oidc.Oidc(oidc.load_config(env_for(provider)))
        with serving_app(create_app(None, STATIC, db, oidc=handler)) as server:
            at = "http://%s:%d" % server.server_address
            # The address is known only once the server is listening.
            handler.cfg = dataclasses.replace(handler.cfg, redirect_url=f"{at}/auth/callback")
            yield at, world


@pytest.fixture
def open_page(browser):  # noqa: F811
    contexts, errors = [], []

    def open_(viewport):
        context = browser.new_context(viewport=viewport)
        contexts.append(context)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.requests = []
        page.on("request", lambda r: page.requests.append(r.url))
        return page

    yield open_
    for context in contexts:
        context.close()
    assert not errors, errors


def _fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def _sign_in(page, at):
    page.goto(f"{at}/auth/login?return_to=/draft")


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_signed_out_then_signed_in_saves_four_decks(site, open_page, viewport):
    at, world = site
    page = open_page(viewport)

    page.goto(f"{at}/draft#{link(draft(*FOUR))}")

    expect(page.locator(".draft")).to_contain_text("Quick draft, 1 Jan 2027")
    expect(page.locator(".decks li")).to_have_count(4)
    expect(page.locator(".decks li").first).to_contain_text("3 drafted, 1 left out")
    assert page.url == f"{at}/draft"
    # Nothing of anybody's, and nothing asked of the site for it.
    expect(page.locator(".draft")).not_to_contain_text("Innistrad")
    assert not [u for u in page.requests if "/api/" in u or "/static/" in u and ".js" in u]
    _fits(page)

    page.get_by_role("link", name="Sign in to save").click()

    expect(page.locator(".draft")).to_contain_text("Innistrad quick draft, 1 Jan 2027.")
    expect(page.locator(".decks li").first).to_contain_text("Your deck")
    expect(page.locator("#gone")).to_contain_text("Bear")
    assert world.run("SELECT COUNT(*) FROM drafts") == [(0,)]
    _fits(page)

    page.get_by_role("button", name="Save 4 decks").click()

    # Saving leads to the pull list, and from there back to the decks' group.
    page.wait_for_url(f"{at}/drafts/*")
    expect(page.locator("h1")).to_have_text("Pull list")
    _fits(page)
    page.get_by_role("link", name="Back to the draft").click()
    page.wait_for_url(f"{at}/deck-groups/*")
    for name in ("Ana", "Bo", "Cy", "Di"):
        expect(page.locator("#list")).to_contain_text(f"{name}'s deck")
    assert page.evaluate("sessionStorage.getItem('dd-draft')") is None


def test_a_rebuilt_and_a_deleted_deck_are_asked_about(site, open_page):
    at, world = site
    page = open_page(PHONE)
    _sign_in(page, at)
    page.goto(f"{at}/draft#{link(draft(player(), player(1, 'Bo')))}")
    page.get_by_role("button", name="Save 2 decks").click()
    page.wait_for_url(f"{at}/drafts/*")

    page.goto(f"{at}/draft#{link(draft(player(), player(1, 'Bo')))}")
    expect(page.locator("#words")).to_contain_text("These decks are already saved")

    world.repo(lambda repo: repo.delete(world.run(
        "SELECT id FROM decks WHERE name = 'Ana''s deck'")[0][0]))
    rebuilt = player(1, "Bo", main=(("elf", "nonfoil", 2),))
    page.goto(f"{at}/draft#{link(draft(player(), rebuilt, player(2, 'Cy')))}")

    button = page.locator("#save")
    expect(button).to_have_text("Save 1 deck")
    expect(page.locator(".draft")).to_contain_text("Already saved decks stay as they are.")
    page.get_by_label("Bring it back").check()
    page.get_by_label("Replace that deck").check()
    expect(button).to_have_text("Save 3 decks")
    _fits(page)
    button.click()
    page.wait_for_url(f"{at}/drafts/*")
    assert world.run("SELECT COUNT(*) FROM decks WHERE name LIKE '%''s deck'") == [(3,)]


def test_not_now_saves_nothing(site, open_page):
    at, world = site
    page = open_page(DESKTOP)
    _sign_in(page, at)
    page.goto(f"{at}/draft#{link(draft())}")

    page.get_by_role("button", name="Not now").click()

    page.wait_for_url(f"{at}/decks")
    assert page.evaluate("sessionStorage.getItem('dd-draft')") is None
    assert world.run("SELECT COUNT(*) FROM drafts") == [(0,)]


@pytest.mark.parametrize("fragment, says", [
    ("#not*base64", "This link is damaged"),
    ("#" + link({"v": 2}), "another version"),
    ("#" + link(draft(cube=9)), "isn’t one of yours"),
    ("", "There is no draft here"),
], ids=["damaged", "another version", "not their cube", "no draft"])
def test_a_link_that_cannot_be_saved_says_so_and_offers_nothing(site, open_page, fragment, says):
    at, _ = site
    page = open_page(DESKTOP)
    _sign_in(page, at)

    page.goto(f"{at}/draft{fragment}")

    expect(page.locator("#words")).to_contain_text(says)
    expect(page.locator(".draft button")).to_have_count(0)


def test_a_drafts_deck_says_so_offers_no_copies_and_deletes_the_draft(site, open_page):
    at, world = site
    page = open_page(DESKTOP)
    _sign_in(page, at)
    page.goto(f"{at}/draft#{link(draft())}")
    page.get_by_role("button", name="Save 2 decks").click()
    page.wait_for_url(f"{at}/drafts/*")
    pull = page.url
    page.get_by_role("link", name="Back to the draft").click()

    expect(page.get_by_role("link", name="Pull list")).to_have_attribute("href", pull[len(at):])
    page.get_by_role("button", name="More").click()
    expect(page.get_by_role("menuitem", name="Delete this draft…")).to_be_visible()
    page.keyboard.press("Escape")
    page.locator("#list a.nm", has_text="Ana's deck").click()

    expect(page.locator("#draft")).to_have_text("From Innistrad quick draft, 1 Jan 2027")
    expect(page.locator("#pull")).to_have_attribute("href", pull[len(at):])
    page.get_by_role("button", name="More").click()
    expect(page.get_by_role("menuitem", name="Delete deck…")).to_be_visible()
    for offered in ("Build from my collection", "Add expected cards to the collection…"):
        expect(page.get_by_role("menuitem", name=offered)).to_have_count(0)
    page.get_by_role("menuitem", name="Delete this draft…").click()
    page.get_by_role("button", name="Delete draft").click()

    page.wait_for_url(f"{at}/decks")
    assert world.run("SELECT COUNT(*) FROM drafts") == [(0,)]
