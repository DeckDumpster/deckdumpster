"""The virtual table's page may read a person's decks and cubes here, and its server may
write drafts here.

The page is at another origin (``MTGC_TABLE_URL``) and asks with the person's own
sign-in cookie. A browser lets it read an answer only when the answer names that
origin. ``TableAccessMiddleware`` is the only thing that names one, and only on
``TABLE_PATH``. It grants reading: what may change something is ``OidcMiddleware``'s.

The table's server writes to ``TABLE_WRITE_PATH`` using ``MTGC_TABLE_KEY`` in
``Authorization: Bearer <key>``. Without the key set those addresses are 404; with it
set, only that key opens them, compared in constant time.
"""

from __future__ import annotations

import hmac
import os
import re
from urllib.parse import urlsplit

from mtg_collector.services.deck_text import table_url

TABLE_PATH = re.compile(r"/api/play/(decks|cubes)(/[0-9]+)?")
TABLE_WRITE_PATH = re.compile(r"/api/play/drafts/[^/]+")
ENV_TABLE_KEY = "MTGC_TABLE_KEY"


def table_key(environ=None) -> str | None:
    """The virtual table server's writing key, or None when unset or blank."""
    env = environ if environ is not None else os.environ
    return env.get(ENV_TABLE_KEY, "").strip() or None


def table_write_refusal(scope) -> tuple[int, str] | None:
    """(status, error) refusing a request to ``TABLE_WRITE_PATH``, or None if admitted.

    Never includes the key in an answer or logs it.
    """
    expected = table_key()
    if expected is None:
        return 404, "Not found"
    headers = [v.decode("latin-1") for k, v in scope["headers"] if k.lower() == b"authorization"]
    if len(headers) != 1:
        return 401, "unauthorized"
    scheme, _, presented = headers[0].partition(" ")
    if (scheme.lower() != "bearer"
            or not hmac.compare_digest(presented.strip().encode(), expected.encode())):
        return 401, "unauthorized"
    return None


class TableAccessMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not TABLE_PATH.fullmatch(scope["path"]):
            await self.app(scope, receive, send)
            return
        added = [(b"vary", b"Origin")]
        table = urlsplit(table_url())
        origin = dict(scope["headers"]).get(b"origin")
        if table.netloc and origin == f"{table.scheme}://{table.netloc}".lower().encode():
            added += [(b"access-control-allow-origin", origin),
                      (b"access-control-allow-credentials", b"true")]

        async def send_with(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), *added]}
            await send(message)

        await self.app(scope, receive, send_with)
