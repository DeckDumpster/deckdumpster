"""Every page's empty state is one component: rules in shared.css, markup from
`emptyState()` in shared.js.

Pages are served through the real page handler, as `test_page_header.py` does;
the helper runs in Chromium, as `test_sets_page.py` runs shared.js.
"""

import re

import pytest
from playwright.sync_api import sync_playwright

from tests.test_page_header import PATHS, STATIC, _get, server  # noqa: F401

#: A selector naming the class: `.empty-state`, its descendants and its action.
RULE = re.compile(r"\.empty-state")


def _without_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


@pytest.mark.parametrize("path", PATHS)
def test_no_routed_page_defines_an_empty_state_rule(server, path):  # noqa: F811
    status, html = _get(server, path)
    assert status == 200
    styles = "".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))
    assert not RULE.search(_without_comments(styles)), f"{path}: page-local .empty-state rule"


def test_only_shared_css_defines_an_empty_state_rule():
    defining = sorted(
        css.name for css in STATIC.rglob("*.css") if RULE.search(_without_comments(css.read_text()))
    )
    assert defining == ["shared.css"]


def test_only_the_helper_writes_the_empty_state_markup():
    hand_written = sorted(
        f.name
        for f in [*STATIC.glob("*.html"), *STATIC.glob("*.js")]
        if f.name != "shared.js" and re.search(r"""class(Name)?\s*=\s*["'`]empty-state""", f.read_text())
    )
    assert hand_written == []


@pytest.mark.parametrize("path", PATHS)
def test_a_page_that_renders_an_empty_state_has_the_helper_and_the_rules(server, path):  # noqa: F811
    _, html = _get(server, path)
    scripts = [html]
    for src in re.findall(r'<script src="(/static/[^"]+)"', html):
        if "/vendor/" not in src and "/static/shared." not in src:
            scripts.append(_get(server, src)[1])
    if not any("emptyState(" in s for s in scripts):
        return
    assert re.search(r'<script src="/static/shared(\.[0-9a-f]+)?\.js"', html), f"{path}: no shared.js"
    assert re.search(r'href="/static/shared(\.[0-9a-f]+)?\.css"', html), f"{path}: no shared.css"


@pytest.fixture(scope="module")
def helper_page():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("<div id='out'></div>")
        page.add_script_tag(path=str(STATIC / "shared.js"))
        yield page
        browser.close()


def _render(page, *args):
    return page.evaluate(
        """args => {
            const out = document.getElementById('out');
            out.innerHTML = emptyState(...args);
            const root = out.firstElementChild;
            return {
                roots: out.children.length,
                cls: root.className,
                parts: [...root.children].map(e => ({
                    tag: e.tagName, text: e.textContent, cls: e.className,
                    href: e.getAttribute('href'), onclick: e.getAttribute('onclick'),
                })),
            };
        }""",
        list(args),
    )


def test_the_helper_renders_the_sentence_then_a_linked_action(helper_page):
    got = _render(helper_page, "No orders yet.", {"label": "Import an order", "href": "/ingestor-order"})
    assert (got["roots"], got["cls"]) == (1, "empty-state")
    assert got["parts"] == [
        {"tag": "P", "text": "No orders yet.", "cls": "", "href": None, "onclick": None},
        {"tag": "A", "text": "Import an order", "cls": "empty-state-action",
         "href": "/ingestor-order", "onclick": None},
    ]


def test_the_helper_renders_a_button_action(helper_page):
    got = _render(helper_page, "No decks yet.", {"label": "New Deck", "onclick": 'open("deck")'})
    assert got["parts"][1] == {
        "tag": "BUTTON", "text": "New Deck", "cls": "empty-state-action",
        "href": None, "onclick": 'open("deck")',
    }


def test_the_helper_escapes_what_it_is_given(helper_page):
    got = _render(helper_page, "No <b>sets</b> yet.")
    assert got["parts"] == [
        {"tag": "P", "text": "No <b>sets</b> yet.", "cls": "", "href": None, "onclick": None}
    ]
