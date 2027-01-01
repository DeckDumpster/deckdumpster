"""A route's answer without HTTP: the function it calls, or one request through the app."""

import functools
import json
from pathlib import Path

from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.native_reply import tenant_opener

STATIC = Path(__file__).resolve().parent.parent / "mtg_collector" / "static"


def answer(db_path, route, *args, get_conn=None):
    """(status, body) of one of ``mtg_collector/routes``' functions on this database."""
    result = route(get_conn or tenant_opener(db_path), *args)
    return result.status, result.obj


@functools.cache
def client(db_path):
    """The app over this database, built once: a page's one action is several requests,
    and building the app for each outlasts a browser test's wait on a loaded host."""
    return TestClient(create_app(None, STATIC, db_path))


def request(db_path, method, url, body=None):
    """(status, body) of one request to the app; a ``body`` of bytes is sent as it is."""
    # json.dumps, not ``json=``: it writes NaN, which a route has to answer too.
    sent = {} if body is None else {"content": body if isinstance(body, bytes) else json.dumps(body)}
    response = client(db_path).request(method, url, **sent)
    return response.status_code, response.json()
