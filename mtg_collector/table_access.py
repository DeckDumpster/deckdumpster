"""The virtual table's page may read a person's decks and cubes here, and nothing else.

The page is at another origin (``MTGC_TABLE_URL``) and asks with the person's own
sign-in cookie. A browser lets it read an answer only when the answer names that
origin. ``TableAccessMiddleware`` is the only thing that names one, and only on
``TABLE_PATH``. It grants reading: what may change something is ``OidcMiddleware``'s.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from mtg_collector.services.deck_text import table_url

TABLE_PATH = re.compile(r"/api/play/(decks|cubes)(/[0-9]+)?")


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
