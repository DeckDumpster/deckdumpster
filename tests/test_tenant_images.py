"""Image key building and validation, and OCR recovery targets. No server.

The S3 behaviour itself (round trip, expiry, versioning, isolation) is in
tests/integration/test_image_store.py against a real S3-compatible server.
"""

from urllib.parse import parse_qs, urlparse

import pytest

from mtg_collector.db import registry
from mtg_collector.tenancy import images, keycrypt, paths

A = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
B = "01BX5ZZKBKACTAV9WEVGEMMVRY"

BAD_NAMES = ["", ".", "..", f"../{B}/ingest/b.jpg", f"../../{B}/ingest/b.jpg", "a/b.jpg", "x\\y", "a\x00b"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    monkeypatch.setenv("MTGC_MASTER_KEY", keycrypt.generate_master_key())
    return tmp_path


@pytest.fixture
def s3_env(monkeypatch):
    monkeypatch.setenv("MTGC_LAKE_S3_BUCKET", "img-bucket")
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)


def test_keys_are_tenant_then_kind_then_name():
    assert images._key(A, "ingest", "a.jpg") == f"tenant-files/{A}/ingest/a.jpg"
    assert images._key(B, "source", "s.png") == f"tenant-files/{B}/source/s.png"
    assert images._key(A, "ingest", "a.jpg") != images._key(B, "ingest", "a.jpg")


def test_single_mode_keys_under_the_fixed_single_segment():
    assert images._key(None, "ingest", "a.jpg") == "tenant-files/single/ingest/a.jpg"
    assert images._key(None, "source", None) == "tenant-files/single/source/"


@pytest.mark.parametrize("bad", BAD_NAMES)
def test_every_bad_name_raises_for_every_operation(s3_env, bad):
    ops = [
        lambda: images.put(A, "ingest", bad, b"x"),
        lambda: images.put(A, "ingest", bad, b"x", create_only=True),
        lambda: images.link(A, "ingest", bad),
        lambda: images.exists(A, "ingest", bad),
        lambda: images.delete(A, "ingest", bad),
        lambda: images.open_temp(A, "ingest", bad).__enter__(),
    ]
    for op in ops:
        with pytest.raises(ValueError):
            op()


@pytest.mark.parametrize("kind", ["", "ingest/", "sources", "..", "INGEST"])
def test_every_bad_kind_raises(s3_env, kind):
    with pytest.raises(ValueError):
        images.put(A, kind, "a.jpg", b"x")
    with pytest.raises(ValueError):
        images.names(A, kind)
    with pytest.raises(ValueError):
        images.link(A, kind, "a.jpg")


def test_bad_tenant_id_refused(s3_env):
    with pytest.raises(paths.InvalidDatabaseId):
        images.link(A.lower(), "ingest", "a.jpg")
    with pytest.raises(paths.InvalidDatabaseId):
        images.names("single", "ingest")


def test_link_is_a_five_minute_presigned_get_for_one_key(s3_env):
    url = urlparse(images.link(A, "ingest", "a.jpg"))
    assert url.path == f"/tenant-files/{A}/ingest/a.jpg"
    assert parse_qs(url.query)["X-Amz-Expires"] == ["300"]


def test_missing_bucket_config_refuses_naming_the_key(monkeypatch):
    monkeypatch.delenv("MTGC_LAKE_S3_BUCKET", raising=False)
    with pytest.raises(images.ImageStoreUnavailable, match="MTGC_LAKE_S3_BUCKET"):
        images.bucket()


def test_recovery_single_mode_is_the_one_db(home):
    assert images.recovery_targets("/x/db.sqlite") == [(None, "/x/db.sqlite")]


def test_recovery_multi_mode_loops_active_tenants_only(home, monkeypatch):
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    conn = registry.open_registry()
    a = registry.create_tenant(conn, "alice@x.org")
    b = registry.create_tenant(conn, "bobby@x.org")
    registry.detach_tenant(conn, "bobby@x.org")
    conn.close()
    assert images.recovery_targets("/x/db.sqlite") == [(a, str(paths.tenant_db_file(a)))]
    assert b not in [t for t, _ in images.recovery_targets("/x/db.sqlite")]
