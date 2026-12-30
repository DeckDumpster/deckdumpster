"""What the native route families share: the answer, its headers, and reading a request.

The handler logic of a family returns a ``Json``; its native route sends it with
``respond``, and ``CrackPackHandler`` with ``_send_result``.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from mtg_collector.access import multitenant_enabled
from mtg_collector.http_cache import (
    CACHE_API,
    compute_etag,
    etag_matches,
    negotiate_gzip,
)
from mtg_collector.tenancy import current_tenant
from mtg_collector.tenancy.connection import tenant_connection


@dataclass(frozen=True)
class Json:
    obj: Any
    status: int = 200


def tenant_opener(db_path: str):
    """A family's ``get_conn``: the requesting tenant's file, the shared one attached."""
    def get_conn():
        from mtg_collector.cli import crack_pack_server as cps

        return tenant_connection(db_path, cps._shared_db_path)

    return get_conn


def request_tenant_id():
    """The requesting tenant's database_id; None is single-tenant mode."""
    tenant = current_tenant()
    return tenant.value if multitenant_enabled() else None


def params(request: Request) -> dict:
    return parse_qs(request.scope["query_string"].decode("latin-1"))


def respond(request: Request, result: Json) -> Response:
    """CrackPackHandler._send_json for an ASGI request: same policy, same headers."""
    body = json.dumps(result.obj).encode()
    content_type = "application/json"
    encoding = None
    if negotiate_gzip(request.headers.get("accept-encoding"), content_type, len(body)):
        encoding = "gzip"
    etag = compute_etag(body, encoding=encoding) if result.status == 200 else None
    headers = {"Cache-Control": CACHE_API, "Vary": "Accept-Encoding"}
    if etag:
        headers["ETag"] = etag
        if etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers=headers)
    if encoding:
        body = gzip.compress(body)
        headers["Content-Encoding"] = encoding
    return Response(body, status_code=result.status, media_type=content_type,
                    headers=headers)


def parse_body(raw: bytes):
    """The JSON body, or a ``Json`` 400 when it is not JSON.

    No body, or ``null``, raises: these routes answered that with a 500.
    """
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return Json({"error": "Invalid JSON"}, 400)
        if data is not None:
            return data
    raise ValueError("the request has no body")


async def respond_to_body(request: Request, act) -> Response:
    """Answer with ``act(body)``, run off the event loop."""
    data = parse_body(await request.body())
    if isinstance(data, Json):
        return respond(request, data)
    return respond(request, await run_in_threadpool(act, data))
