"""The HTML pages this server serves, as data instead of an if/elif chain.

`routes/pages.py` serves every page through :func:`match_page_route`, so this tuple
is not a description of the routing — it *is* the routing. That matters because
the nav-reachability suite (`tests/ui/test_nav_reachability.py`) reads the same
tuple to assert every page can be reached from the homepage: a route added here
is a route the test demands a nav link for, and there is no second list to keep
in step. Adding a page any other way (a route of its own) both bypasses this
table and escapes that check, which is exactly the gap that let a nav group go
stale unnoticed.

API endpoints are routes in `mtg_collector/routes/`. They are not pages, nobody
navigates to one, and their parsing has no shape in this table.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from mtg_collector.search.keywords import offered_keywords

#: The one page served to someone not signed in, or with no account: an invite link.
INVITE_ROUTE = "/invite/{token}"
INVITE_PATH = re.compile(r"/invite/([A-Za-z0-9_-]+)/?")
#: The other page a stranger may open: a finished draft, which rides in the link.
DRAFT_ROUTE = "/draft"
DRAFT_PATH = re.compile(r"/draft/?")


@dataclass(frozen=True)
class PageRoute:
    """One user-facing HTML page.

    `parametrized` routes match by prefix, the way `/card/:set/:cn` and
    `/decks/:id` do: the server hands the same file to every path under the
    prefix and the page reads its own id out of `location.pathname`.
    """

    path: str
    template: str
    parametrized: bool = False
    #: Called as the page is served; its value is spliced in as /*INIT_DATA*/
    #: (see `routes/pages.py`).
    init_data: Callable[[], object] | None = None


PAGE_ROUTES: tuple[PageRoute, ...] = (
    PageRoute("/", "index.html"),
    # Shown once to each account; routes/pages.py sends them here.
    PageRoute("/welcome", "welcome.html"),
    PageRoute("/friends", "friends.html"),
    # /invite/:token → what an invite link reads to whoever opens it
    PageRoute("/invite/", "invite.html", parametrized=True),
    PageRoute("/crack", "boosters.html"),
    PageRoute("/sheets", "boosters.html"),
    PageRoute("/collection", "collection.html"),
    # /draft#… → a finished draft from the virtual table, to save as decks
    PageRoute("/draft", "draft.html"),
    # /drafts/:id → a saved draft's pull list (JS reads pathname)
    PageRoute("/drafts/", "pull.html", parametrized=True),
    PageRoute("/sealed", "sealed.html"),
    PageRoute("/deck-builder", "builder.html"),
    PageRoute("/deck-builder/", "builder.html", parametrized=True),
    # The index pages are one page; lists.js reads which from the path.
    PageRoute("/decks", "lists.html"),
    # /decks/:id → one deck (JS reads pathname)
    PageRoute("/decks/", "deck.html", parametrized=True),
    # /deck-groups/:id → one group and the decks in it (JS reads pathname)
    PageRoute("/deck-groups/", "lists.html", parametrized=True),
    PageRoute("/cubes", "lists.html"),
    # /cubes/:id → one cube's breakdown (JS reads pathname)
    PageRoute("/cubes/", "cube.html", parametrized=True),
    PageRoute("/binders", "lists.html"),
    # /binders/:id → one binder's copies (JS reads pathname)
    PageRoute("/binders/", "binder.html", parametrized=True),
    PageRoute("/boxes", "lists.html"),
    # /boxes/:id → one box's copies (JS reads pathname)
    PageRoute("/boxes/", "box.html", parametrized=True),
    PageRoute("/search-help", "search-help.html", init_data=lambda: offered_keywords()),
    PageRoute("/set-value", "set_value.html"),
    PageRoute("/sets", "lists.html"),
    # /sets/:set_code → the binder grid. The set code is read from the
    # path by the page itself, the way /card/:set/:cn does it.
    PageRoute("/sets/", "set_browse.html", parametrized=True),
    # /card/:set/:cn → card detail page
    PageRoute("/card/", "card_detail.html", parametrized=True),
    PageRoute("/upload", "upload.html"),
    PageRoute("/recent", "review.html"),
    PageRoute("/process", "review.html"),
    PageRoute("/disambiguate", "review.html"),
    PageRoute("/ingest-corners", "ingest_corners.html"),
    PageRoute("/batches", "lists.html"),
    PageRoute("/corner-batches", "lists.html"),
    # /batches/:id → batch detail page (JS reads pathname)
    PageRoute("/batches/", "batch_detail.html", parametrized=True),
    # /import?k=order|list|ids → one page for the three imports (JS reads the query)
    PageRoute("/import", "import.html"),
    # The three pages it replaced; each opens its own tab.
    PageRoute("/ingestor-ids", "import.html"),
    PageRoute("/ingestor-order", "import.html"),
    PageRoute("/import-csv", "import.html"),
    PageRoute("/orders", "lists.html"),
    # /orders/:id → order detail page (JS reads pathname)
    PageRoute("/orders/", "order_detail.html", parametrized=True),
)

_EXACT = {r.path: r for r in PAGE_ROUTES if not r.parametrized}
# Longest prefix first, so /decks/ cannot shadow a longer prefix added under it.
_PREFIXES = tuple(
    sorted((r for r in PAGE_ROUTES if r.parametrized), key=lambda r: -len(r.path))
)


def match_page_route(path: str) -> PageRoute | None:
    """The page route serving `path`, or None if `path` is not a page.

    Exact routes win over prefixes, which is what keeps `/deck-builder` (starting
    a deck) distinct from `/deck-builder/:id` even though both end up at the
    same file.
    """
    exact = _EXACT.get(path)
    if exact is not None:
        return exact
    for route in _PREFIXES:
        if path.startswith(route.path):
            return route
    return None
