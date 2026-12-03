"""The image half of the isolation gate, against the two-tenant stack (sp-3n6ee7).

Moved from tests/test_isolation_gate.py: images live in S3 now, so the proof needs
a real bucket behind the published port. Same names, same claims.
"""

import pytest

pytestmark = pytest.mark.usefixtures("two_tenants", "clean_image_rows")


def _put(stack, handle, name, body):
    stack.s3.put_object(
        Bucket=stack.bucket, Key=f"tenant-files/{stack.ids[handle]}/ingest/{name}", Body=body
    )


def _row(stack, handle, name):
    stack.sql(handle, "INSERT INTO ingest_images (filename, stored_name, md5, created_at, updated_at) "
              "VALUES (?, ?, ?, '2026-01-01', '2026-01-01')", name, name, "x")


def _fetch(stack, who, name):
    """Follow the route's redirect the way a browser would: the link, from in-network."""
    status, headers, _ = getattr(stack, who).raw_noredirect("GET", f"/api/ingest/image/{name}")
    assert status == 302, status
    return stack.fetch_in_container(headers["Location"])


def test_b_cannot_fetch_a_image(two_tenants):
    _put(two_tenants, "alice", "a.jpg", b"alice-bytes")
    _row(two_tenants, "alice", "a.jpg")
    assert _fetch(two_tenants, "alice", "a.jpg") == b"alice-bytes"  # control arm
    assert two_tenants.bobby.raw("GET", "/api/ingest/image/a.jpg")[0] == 404


def test_one_filename_two_tenants_two_files(two_tenants):
    for who in ("alice", "bobby"):
        _row(two_tenants, who, "same.jpg")
    _put(two_tenants, "alice", "same.jpg", b"A")
    _put(two_tenants, "bobby", "same.jpg", b"B")
    assert _fetch(two_tenants, "alice", "same.jpg") == b"A"
    assert _fetch(two_tenants, "bobby", "same.jpg") == b"B"


@pytest.mark.parametrize("name", [
    "../{a}/ingest/a.jpg",
    "..%2F{a}%2Fingest%2Fa.jpg",
    "%2e%2e/{a}/ingest/a.jpg",
    "..\\{a}\\ingest\\a.jpg",
])
def test_b_cannot_reach_a_image_by_path(two_tenants, name):
    _put(two_tenants, "alice", "a.jpg", b"alice-bytes")
    path = "/api/ingest/image/" + name.format(a=two_tenants.ids["alice"])
    status, body = two_tenants.bobby.raw("GET", path)
    assert status == 404
    assert b"alice-bytes" not in body


def test_no_image_is_served_from_the_pre_tenancy_global_dir(two_tenants):
    # The demo dataset's images sit under tenant-files/single/ (single-tenant mode's
    # segment); neither tenant is served one, nor anything from a global location.
    assert two_tenants.keys("tenant-files/single/ingest/"), "the demo images were not stored"
    for handle in ("alice", "bobby"):
        _row(two_tenants, handle, "sample_brimstone_mage.jpg")
    for who in (two_tenants.alice, two_tenants.bobby):
        assert who.raw("GET", "/api/ingest/image/sample_brimstone_mage.jpg")[0] == 404
