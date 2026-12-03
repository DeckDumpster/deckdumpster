"""Where a tenant's photos live: S3, behind one module (sp-3n6ee7).

Objects are `s3://$MTGC_LAKE_S3_BUCKET/tenant-files/<database_id>/<kind>/<name>`
where kind is `ingest` or `source`. `tenant_id` None (single-tenant mode) uses the
fixed segment `single`, which a ULID can never equal. No function takes a key or a
path from a caller: the tenant, the kind and one validated filename are the only
inputs, and the key is built in `_key`. The endpoint comes only from boto3's
`AWS_ENDPOINT_URL`.
"""

import contextlib
import os
import re
import tempfile
from pathlib import Path
from typing import Iterator, Optional, Union

from mtg_collector.tenancy import paths

_FILENAME_RE = re.compile(r"[^/\\\x00]+")
KINDS = ("ingest", "source")
SINGLE_SEGMENT = "single"
LINK_EXPIRES = 300
_BUCKET_ENV = "MTGC_LAKE_S3_BUCKET"
# What an S3 server answers a conditional create when the key is already held.
_HELD_CODES = ("PreconditionFailed", "412", "ConditionalRequestConflict")


class ImageMissing(LookupError):
    """The object the name addresses does not exist."""


class ImageExists(FileExistsError):
    """`create_only` was asked for a name already held."""


class ImageStoreUnavailable(RuntimeError):
    """S3 could not be reached or refused the request."""


def bucket() -> str:
    value = os.environ.get(_BUCKET_ENV, "").strip()
    if not value:
        raise ImageStoreUnavailable(
            f"{_BUCKET_ENV} is not set: tenant images live in S3 and have nowhere to go"
        )
    return value


def _check_name(name: str) -> str:
    if not isinstance(name, str) or name in ("", ".", "..") or not _FILENAME_RE.fullmatch(name):
        raise ValueError(f"not a plain image filename: {name!r}")
    return name


def _key(tenant_id: Optional[str], kind: str, name: Optional[str]) -> str:
    """The one place an object key is built. `name` None gives the kind's prefix."""
    if kind not in KINDS:
        raise ValueError(f"image kind must be one of {KINDS}, not {kind!r}")
    segment = SINGLE_SEGMENT if tenant_id is None else paths.validate_database_id(tenant_id)
    prefix = f"tenant-files/{segment}/{kind}/"
    return prefix if name is None else prefix + _check_name(name)


def _client():
    import boto3
    from botocore.config import Config

    # SigV4 explicitly: boto3's default for a presigned S3 GET in us-east-1 is the
    # legacy SigV2 query form, which carries `Expires=` and not `X-Amz-Expires=`.
    return boto3.client("s3", config=Config(signature_version="s3v4"))


def _not_found(exc) -> bool:
    code = str(exc.response.get("Error", {}).get("Code", ""))
    return code in ("404", "NoSuchKey", "NotFound")


@contextlib.contextmanager
def _s3_errors():
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        yield
    except (BotoCoreError, ClientError) as exc:
        if isinstance(exc, ClientError) and _not_found(exc):
            raise
        raise ImageStoreUnavailable(f"image store request failed: {exc}") from exc


def put(tenant_id: Optional[str], kind: str, name: str, data: Union[bytes, Path, str],
        *, create_only: bool = False) -> str:
    """Store `data` (bytes, or a local path to read) as the named object; return S3's ETag."""
    key = _key(tenant_id, kind, name)
    body = data if isinstance(data, (bytes, bytearray)) else Path(data).read_bytes()
    extra = {"IfNoneMatch": "*"} if create_only else {}
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        response = _client().put_object(Bucket=bucket(), Key=key, Body=bytes(body), **extra)
    except ClientError as exc:
        if create_only and exc.response.get("Error", {}).get("Code") in _HELD_CODES:
            raise ImageExists(f"{kind} image {name!r} already exists") from exc
        raise ImageStoreUnavailable(f"image store request failed: {exc}") from exc
    except BotoCoreError as exc:
        raise ImageStoreUnavailable(f"image store request failed: {exc}") from exc
    return response["ETag"].strip('"')


@contextlib.contextmanager
def open_temp(tenant_id: Optional[str], kind: str, name: str) -> Iterator[Path]:
    """Yield a local temp copy of the object, deleted on exit."""
    from botocore.exceptions import ClientError

    key = _key(tenant_id, kind, name)
    with tempfile.TemporaryDirectory(prefix="mtgc-image-") as tmp:
        dest = Path(tmp) / name
        try:
            with _s3_errors():
                _client().download_file(bucket(), key, str(dest))
        except ClientError as exc:
            if _not_found(exc):
                raise ImageMissing(f"no {kind} image {name!r}") from exc
            raise
        yield dest


def _presign(tenant_id: Optional[str], kind: str, name: str, expires: int) -> str:
    key = _key(tenant_id, kind, name)
    with _s3_errors():
        return _client().generate_presigned_url(
            "get_object", Params={"Bucket": bucket(), "Key": key}, ExpiresIn=expires
        )


def link(tenant_id: Optional[str], kind: str, name: str) -> str:
    """A presigned GET for the object, good for LINK_EXPIRES seconds."""
    return _presign(tenant_id, kind, name, LINK_EXPIRES)


def etag(tenant_id: Optional[str], kind: str, name: str) -> Optional[str]:
    """The object's ETag (for a single-part SSE-S3 object, its body's MD5), or None if absent."""
    from botocore.exceptions import ClientError

    key = _key(tenant_id, kind, name)
    try:
        with _s3_errors():
            response = _client().head_object(Bucket=bucket(), Key=key)
    except ClientError:
        return None
    return response["ETag"].strip('"')


def exists(tenant_id: Optional[str], kind: str, name: str) -> bool:
    return etag(tenant_id, kind, name) is not None


def names(tenant_id: Optional[str], kind: str) -> list[str]:
    prefix = _key(tenant_id, kind, None)
    out: list[str] = []
    with _s3_errors():
        pages = _client().get_paginator("list_objects_v2").paginate(Bucket=bucket(), Prefix=prefix)
        for page in pages:
            out.extend(o["Key"][len(prefix):] for o in page.get("Contents", []))
    return sorted(out)


def delete(tenant_id: Optional[str], kind: str, name: str) -> None:
    key = _key(tenant_id, kind, name)
    with _s3_errors():
        _client().delete_object(Bucket=bucket(), Key=key)


def multitenant_enabled() -> bool:
    return bool(os.environ.get("MTGC_MULTITENANT"))


def recovery_targets(single_db_path: str) -> list[tuple[Optional[str], str]]:
    """(tenant_id, db_path) for every database whose pending OCR must be recovered.

    Single-tenant mode: the one configured database, tenant None. Multi mode:
    every active tenant in the registry — a detached or purged one has no
    business consuming OCR — and never the single path.
    """
    if not multitenant_enabled():
        return [(None, single_db_path)]
    from mtg_collector.db import registry

    conn = registry.open_registry(create=False)
    try:
        rows = registry.list_tenants(conn)
    finally:
        conn.close()
    return [
        (r["database_id"], str(paths.tenant_db_file(r["database_id"])))
        for r in rows
        if registry.state(r) == "active"
    ]
