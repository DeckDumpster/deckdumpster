"""Which page each deck URL serves, and what the rebuilt builder leaves out (sp-55jrnr).

Tier 1 -- no container, no network, no browser. The pages are served through the real
handler on a bare socket and read as markup; `test_deck_status_filter.py` walks them.

To run: uv run pytest tests/test_builder_page.py -v
"""

import pytest

from tests.test_page_header import _get, server  # noqa: F401 -- a fixture


@pytest.mark.parametrize("path", ["/deck-builder", "/deck-builder/1"])
def test_the_builder_urls_serve_the_rebuilt_page_with_no_filter_dropdown(server, path):  # noqa: F811
    status, html = _get(server, path)
    assert status == 200
    assert "/static/builder." in html
    assert "<select" not in html


def test_a_deck_url_keeps_the_deck_page(server):  # noqa: F811
    status, html = _get(server, "/decks/1")
    assert status == 200
    assert "/static/deck." in html
    assert "/static/builder." not in html


def test_the_decks_list_offers_a_new_commander_deck_from_its_menu(server):  # noqa: F811
    status, html = _get(server, "/decks")
    assert status == 200
    assert "/static/lists." in html
    _, script = _get(server, "/static/lists.js")
    assert "{ label: 'New Commander deck…', href: '/deck-builder' }" in script
