"""The one card-entry field and its dropdown (sp-0xolvf).

Tier 1 -- no container, no network. The real `static/card-entry.js` runs on a stand-in
page in Chromium with the search passed in by each test, as `test_tcg_batched_entry.py`
drives its script.

To run: uv run pytest tests/test_card_entry.py -v
"""

from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps

SCRIPT = Path(cps.__file__).resolve().parent.parent / "static" / "card-entry.js"
ORIGIN = "http://mtgc.test"

_PAGE = """<!doctype html><title>field</title>
<style>.ac-dropdown { display: none } .ac-dropdown.open { display: block }</style>
<div><input id="q"></div><button id="next">next</button>
<script src="/card-entry.js"></script>
<script>
window.calls = []; window.picked = []; window.enters = 0;
window.rows = [
  {key: 'a', label: 'Alpha', image: '/a.jpg', set: 'M10 #1', owned: 3},
  {key: 'b', label: 'Beta', set: 'ISD #2', owned: 0},
  {key: 'k', label: 't:', hint: 'Type', cat: 'card'},
];
window.field = cardEntry(document.getElementById('q'), {
  listId: 'list',
  search: (text) => { calls.push(text); return window.answer(text); },
  onPick: (row, action) => picked.push(action ? `${row.key}:${action}` : row.key),
});
window.answer = () => window.rows;
document.getElementById('q').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.defaultPrevented) enters++;
});
</script>"""


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser):
    ctx = browser.new_context()
    p = ctx.new_page()
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))

    def answer(route):
        if route.request.url.endswith("/card-entry.js"):
            route.fulfill(status=200, content_type="text/javascript", body=SCRIPT.read_bytes())
        elif route.request.url == f"{ORIGIN}/":
            route.fulfill(status=200, content_type="text/html", body=_PAGE)
        else:
            route.fulfill(status=404, body="")

    p.route("**/*", answer)
    p.goto(f"{ORIGIN}/")
    yield p
    assert not errors, errors
    ctx.close()


def _picked(page):
    return page.evaluate("window.picked")


def _open(page):
    page.fill("#q", "al")
    expect(page.locator("#list .ac-item")).to_have_count(3)


def _active(page):
    return page.locator("#list .ac-item.active .ac-label").all_inner_texts()


def test_the_field_runs_the_search_it_was_given_on_each_keystroke(page):
    page.locator("#q").press_sequentially("abc")
    expect(page.locator("#list .ac-item")).to_have_count(3)
    assert page.evaluate("window.calls.slice(-3)") == ["a", "ab", "abc"]


def test_one_row_per_result_and_a_card_result_shows_image_set_and_owned_count(page):
    _open(page)
    alpha, beta, keyword = page.locator("#list .ac-item").all()
    assert alpha.locator("img").get_attribute("src") == "/a.jpg"
    expect(alpha).to_contain_text("Alpha")
    expect(alpha).to_contain_text("M10 #1")
    expect(alpha).to_contain_text("3 owned")
    expect(beta).to_contain_text("0 owned")
    assert keyword.locator("img").count() == 0
    assert "owned" not in keyword.inner_text()
    expect(keyword).to_contain_text("Type")


def test_arrows_move_the_highlight_and_enter_returns_the_highlighted_result(page):
    _open(page)
    assert _active(page) == []
    page.press("#q", "ArrowDown")
    page.press("#q", "ArrowDown")
    assert _active(page) == ["Beta"]
    page.press("#q", "ArrowUp")
    assert _active(page) == ["Alpha"]
    page.press("#q", "ArrowDown")
    page.press("#q", "Enter")
    assert _picked(page) == ["b"]
    assert page.evaluate("window.enters") == 0
    expect(page.locator("#list")).to_be_hidden()


def test_tab_returns_the_highlighted_result_and_the_first_when_none_is(page):
    _open(page)
    page.press("#q", "ArrowDown")
    page.press("#q", "ArrowDown")
    page.press("#q", "Tab")
    _open(page)
    page.fill("#q", "alp")
    expect(page.locator("#list .ac-item")).to_have_count(3)
    page.press("#q", "Tab")
    assert _picked(page) == ["b", "a"]
    expect(page.locator("#q")).to_be_focused()


def test_enter_with_nothing_highlighted_is_left_to_the_page(page):
    _open(page)
    page.press("#q", "Enter")
    assert _picked(page) == []
    assert page.evaluate("window.enters") == 1


def test_a_click_returns_the_clicked_result(page):
    _open(page)
    page.locator("#list .ac-item", has_text="Beta").click()
    assert _picked(page) == ["b"]
    expect(page.locator("#list")).to_be_hidden()
    expect(page.locator("#q")).to_be_focused()


def test_escape_closes_and_so_does_leaving_the_field(page):
    _open(page)
    page.press("#q", "Escape")
    expect(page.locator("#list")).to_be_hidden()
    _open(page)
    page.locator("#next").focus()
    expect(page.locator("#list")).to_be_hidden()


def test_a_slow_answer_does_not_reopen_a_closed_field_or_let_a_key_take_an_old_row(page):
    _open(page)
    page.evaluate("() => { window.answer = () => new Promise(r => { window.release = r; }); }")
    page.fill("#q", "alx")
    page.press("#q", "ArrowDown")
    page.press("#q", "Enter")
    assert _picked(page) == []
    page.press("#q", "Escape")
    page.evaluate("async () => { window.release(window.rows); await null; }")
    expect(page.locator("#list")).to_be_hidden()


def test_a_note_is_shown_with_or_without_rows_and_is_never_picked(page):
    page.evaluate("() => { window.answer = () => ({rows: [], note: 'No results found'}); }")
    page.fill("#q", "zz")
    expect(page.locator("#list")).to_contain_text("No results found")
    page.press("#q", "ArrowDown")
    page.press("#q", "Enter")
    page.locator("#list .ac-note").click()
    assert _picked(page) == []


def test_a_failed_search_says_why_and_leaves_no_earlier_row_to_pick(page):
    _open(page)
    page.evaluate("() => { window.answer = () => Promise.reject(new Error('database is locked')); }")
    page.fill("#q", "alx")
    expect(page.locator("#list")).to_have_text("Search failed: database is locked")
    page.press("#q", "Tab")
    assert _picked(page) == []


def test_a_rows_button_returns_the_row_with_that_action_and_the_row_itself_none(page):
    page.evaluate("""() => { window.answer = () => [{...window.rows[0],
        actions: [{id: 'list', label: 'Add to list'}, {id: 'copy', label: 'Add a copy'}]}]; }""")
    page.fill("#q", "al")
    page.get_by_role("button", name="Add a copy").click()
    page.fill("#q", "alp")
    page.locator("#list .ac-label").click()
    assert _picked(page) == ["a:copy", "a"]
