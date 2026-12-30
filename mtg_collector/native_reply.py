"""What the native route families share: the answer, its headers, and reading a request.

The handler logic of a family returns a ``Json``; its native route sends it with
``respond``.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from mtg_collector.access import multitenant_enabled
from mtg_collector.http_cache import (
    CACHE_API,
    RangeNotSatisfiable,
    compute_etag,
    etag_matches,
    negotiate_gzip,
    parse_range,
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


def raw_path(request: Request) -> str:
    """The path as sent, still percent-encoded and without the query."""
    return urlparse(request.scope["raw_path"].decode("latin-1")).path


def params(request: Request) -> dict:
    return parse_qs(request.scope["query_string"].decode("latin-1"))


def send(request: Request, body: bytes, content_type: str, cache_control: str, *,
         status: int = 200, ranges: bool = False) -> Response:
    """The one way a cached body leaves this server (de-dai).

    Every caller names what the response IS -- a document, a content-addressed
    asset, an API payload -- and the caching rules follow from that.

    Handles, in order: conditional revalidation (If-None-Match -> 304), byte
    ranges, then content encoding.  A Range request forces identity so the
    range is always a range of the representation whose ETag we quote.
    """
    ranging = status == 200 and ranges and bool(request.headers.get("range"))
    encoding = None
    if not ranging and negotiate_gzip(
            request.headers.get("accept-encoding"), content_type, len(body)):
        encoding = "gzip"

    etag = compute_etag(body, encoding=encoding) if status == 200 else None
    headers = {"Cache-Control": cache_control, "Vary": "Accept-Encoding"}
    if etag:
        headers["ETag"] = etag
        if etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers=headers)

    if encoding:
        body = gzip.compress(body)

    if ranging:
        try:
            span = parse_range(request.headers.get("range"), len(body))
        except RangeNotSatisfiable:
            return Response(status_code=416, headers={
                "Content-Range": f"bytes */{len(body)}", **headers})
        if span:
            start, end = span
            return Response(body[start:end + 1], status_code=206, headers={
                "Content-Type": content_type,
                "Content-Range": f"bytes {start}-{end}/{len(body)}",
                "Accept-Ranges": "bytes", **headers})

    headers["Content-Type"] = content_type
    if encoding:
        headers["Content-Encoding"] = encoding
    elif ranges:
        # Advertised only on identity responses.  A client that ranged a
        # gzipped representation would be quoting an ETag we never minted.
        headers["Accept-Ranges"] = "bytes"
    return Response(body, status_code=status, headers=headers)


def respond(request: Request, result: Json) -> Response:
    """A ``Json`` as the API sends it."""
    return send(request, json.dumps(result.obj).encode(), "application/json", CACHE_API,
                status=result.status)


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
