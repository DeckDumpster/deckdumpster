"""/api/search is an alias of /api/collection, not a second implementation.

Tier 1 — no container, no network. Drives the app's routes in-process, so the
assertion is about routing rather than about any particular payload.

Why this is worth pinning. /api/search was given its own handler once
(``_api_search``), and 24fc389 later pointed the route at ``_api_collection``
without deleting it. The orphan sat there for four months looking live, and was
read as live: it kept an unbounded query and a ``_bulk_attach_prices`` call that
builds an ``IN (...)`` clause holding two bound parameters per unique card in
the result — the shape de-ckq removed from /api/collection, which at catalogue
scale reached 219,952 parameters against a SQLITE_MAX_VARIABLE_NUMBER of
250,000. Nothing served it, so nothing caught it.

The defence is structural, not a budget: while one handler serves both routes,
/api/collection's page bounds and query shape are /api/search's too, and there
is no second copy to drift. A reintroduced second handler fails these tests.
"""

import ast
import inspect
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.native_reply import Json
from mtg_collector.routes import collection


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?q=lightning",
        "?q=is%3Aunowned",
        "?q=t%3Acreature&sort=cmc&order=desc",
        "?q=is%3Aunowned&limit=250&offset=500",
        "?expand=copies",
        "?cards=lci%3A150",
    ],
)
def test_search_dispatches_to_the_collection_handler(query, tmp_path):
    """Every /api/search request lands in collection_list, params untouched."""
    client = TestClient(create_app(None, tmp_path, str(tmp_path / "nodb.sqlite")))

    with patch.object(collection, "collection_list", return_value=Json({})) as collection_list:
        client.get(f"/api/search{query}")
        client.get(f"/api/collection{query}")

    assert collection_list.call_count == 2, "/api/search did not reach collection_list"
    from_search, from_collection = collection_list.call_args_list
    assert from_search.args[1] == from_collection.args[1], (
        "/api/search and /api/collection handed collection_list different params"
    )


def test_search_route_body_is_only_the_collection_call():
    """The alias delegates and nothing else — no pre/post-processing.

    A route that massaged params or post-filtered the result would be a second
    implementation wearing the alias, and the dispatch test above would not see
    it.
    """
    tree = ast.parse(inspect.getsource(collection))
    (route,) = [
        node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
        and any('/api/search' in ast.unparse(d) for d in node.decorator_list)
    ]

    statements = [ast.unparse(statement) for statement in route.body]

    assert statements == ["return respond(request, collection_list(get_conn, params(request), request_tenant_id()))"], statements
