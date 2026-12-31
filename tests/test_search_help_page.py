"""/search-help draws its terms from the search registry as the page is served."""

import json
import re

from mtg_collector.cli import page_routes
from mtg_collector.search.keywords import load_keywords, offered_keywords
from tests.test_page_header import _get, server  # noqa: F401


def _served_terms(server):  # noqa: F811
    status, html = _get(server, "/search-help")
    assert status == 200
    return json.loads(re.search(r"const terms = (.*);", html).group(1))


def test_the_page_is_served_with_the_registry(server):  # noqa: F811
    assert _served_terms(server) == offered_keywords()


def test_a_term_added_to_the_registry_is_on_the_page(server, monkeypatch):  # noqa: F811
    added = {"canonical": "test_term", "aliases": ["zz"], "operators": [":"], "help": "A test term"}
    monkeypatch.setattr(page_routes, "offered_keywords", lambda: [*load_keywords(), added])
    assert added in _served_terms(server)
