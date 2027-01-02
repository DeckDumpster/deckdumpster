"""``/drafts/<id>``, a saved draft's pull list, in a real browser at desktop and phone size.

To run: uv run pytest tests/test_pull_page.py -v
"""

from contextlib import closing

import pytest
from playwright.sync_api import expect

from mtg_collector.asgi_app import create_app
from mtg_collector.db.connection import open_connection
from mtg_collector.services.drafts import save_draft
from tests.live_server import serving_app
from tests.test_deck_status_filter import World, browser  # noqa: F401 (fixture)
from tests.test_drafts import draft, packs_player, player, stock
from tests.test_isolation_gate import STATIC

DESKTOP, PHONE = {"width": 1280, "height": 900}, {"width": 390, "height": 844}
CARDS = 30


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    world = World(str(tmp_path / "pull.sqlite"))
    stock(world)
    for i in range(CARDS):
        pid = world.card(f"c{i:02}", f"Card {i:02}")
        for copy_id in world.own(pid):
            world.run("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, 1)", copy_id)
    cards = [(f"c{i:02}", "nonfoil", 1) for i in range(CARDS)]
    with closing(open_connection(world.path)) as conn:
        done = save_draft(conn, draft(player(0, "Ana", main=cards[::2], side=()),
                                      player(1, "Bo", main=cards[1::2], side=())))
        conn.commit()
    with serving_app(create_app(None, STATIC, world.path)) as server:
        yield "http://%s:%d" % server.server_address, done["draft_id"]


@pytest.fixture
def open_page(browser):  # noqa: F811
    contexts, errors = [], []

    def open_(viewport):
        context = browser.new_context(viewport=viewport)
        contexts.append(context)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        return page

    yield open_
    for context in contexts:
        context.close()
    assert not errors, errors


def _whole_card_lines_in_view(page):
    return page.evaluate("""[...document.querySelectorAll('.lines li')].filter(li => {
        const box = li.getBoundingClientRect();
        return box.top >= 0 && box.bottom <= innerHeight;
    }).length""")


@pytest.mark.parametrize("viewport,least", [(DESKTOP, 9), (PHONE, 8)], ids=["desktop", "phone"])
def test_ticks_are_kept_and_ticking_does_not_move_the_page(site, open_page, viewport, least):
    at, draft_id = site
    page = open_page(viewport)
    page.goto(f"{at}/drafts/{draft_id}")

    expect(page.locator("#count")).to_have_text("0 of 30 cards")
    assert _whole_card_lines_in_view(page) >= least
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    row = page.locator(".lines li", has_text="Card 20")
    row.scroll_into_view_if_needed()
    before = page.evaluate("scrollY")
    row.locator(".what").click()
    expect(page.locator("#count")).to_have_text("1 of 30 cards")
    expect(row.locator("input")).to_be_checked()
    assert page.evaluate("scrollY") == before

    page.reload()
    expect(row.locator("input")).to_be_checked()
    second = open_page(viewport)
    second.goto(f"{at}/drafts/{draft_id}")
    expect(second.locator("#count")).to_have_text("1 of 30 cards")

    second.get_by_role("button", name="Bo", exact=True).click()
    expect(second.locator("#count")).to_have_text("0 of 15 cards")
    second.get_by_role("button", name="Put back").click()
    expect(second.locator("h1")).to_have_text("Put back")
    expect(second.locator(".lines .badge")).to_have_count(0)
    expect(second.get_by_text("Basic lands, not from the cube")).to_have_count(0)


def test_a_pack_draft_is_a_line_a_pack_and_ticks_as_packs(tmp_path, monkeypatch, open_page):
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    world = World(str(tmp_path / "packs.sqlite"))
    stock(world)
    with closing(open_connection(world.path)) as conn:
        done = save_draft(conn, draft(packs_player(0, "Ana", 50), packs_player(1, "Bo", 51),
                                      kind="packs"))
        conn.commit()
    with serving_app(create_app(None, STATIC, world.path)) as server:
        page = open_page(PHONE)
        page.goto("http://%s:%d/drafts/%d" % (*server.server_address, done["draft_id"]))

        expect(page.locator(".lines li")).to_have_count(2)
        page.locator(".lines li", has_text="Pack 50").locator(".what").click()

        expect(page.locator("#count")).to_have_text("1 of 2 packs")
        expect(page.locator(".lines li", has_text="Pack 51")).to_contain_text("Bo")
