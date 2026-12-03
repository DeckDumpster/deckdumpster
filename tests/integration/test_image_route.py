"""The photo routes answer 302 to a 5-minute presigned S3 link (sp-t2eyoa).

Against the two-tenant stack: alice holds the demo data, bobby none, and the
bucket is a real MinIO. The signed link names the in-network endpoint, so it is
followed from inside the container.
"""

import re

import pytest

pytestmark = pytest.mark.usefixtures("two_tenants", "clean_image_rows")


def _put(stack, handle, kind, name, body):
    stack.s3.put_object(
        Bucket=stack.bucket, Key=f"tenant-files/{stack.ids[handle]}/{kind}/{name}", Body=body
    )


def _ingest_row(stack, handle, name):
    stack.sql(handle, "INSERT INTO ingest_images (filename, stored_name, md5, created_at, updated_at) "
              "VALUES (?, ?, ?, '2026-01-01', '2026-01-01')", name, name, "x")


def _get(who, path):
    return who.raw_noredirect("GET", path)


def test_ingest_image_redirects_to_a_signed_link_and_the_link_serves_the_bytes(two_tenants):
    _put(two_tenants, "alice", "ingest", "r1.jpg", b"alice-ingest")
    _ingest_row(two_tenants, "alice", "r1.jpg")
    status, headers, body = _get(two_tenants.alice, "/api/ingest/image/r1.jpg")
    assert status == 302 and body == b""
    assert "X-Amz-Expires=300" in headers["Location"]
    assert two_tenants.fetch_in_container(headers["Location"]) == b"alice-ingest"


def test_source_image_redirects_for_a_collection_row(two_tenants):
    _put(two_tenants, "alice", "source", "s1.jpg", b"alice-source")
    two_tenants.sql("alice", "UPDATE collection SET source_image = ? WHERE id = (SELECT MIN(id) FROM collection)",
                    "s1.jpg")
    status, headers, _ = _get(two_tenants.alice, "/api/source-image/s1.jpg")
    assert status == 302 and "X-Amz-Expires=300" in headers["Location"]
    assert two_tenants.fetch_in_container(headers["Location"]) == b"alice-source"


def test_corner_photo_with_only_a_lineage_row_is_served(two_tenants):
    _put(two_tenants, "alice", "ingest", "corners_1.jpg", b"corner")
    two_tenants.sql(
        "alice",
        "INSERT INTO ingest_lineage (collection_id, image_md5, image_path, card_index, created_at) "
        "VALUES ((SELECT MIN(id) FROM collection), 'x', ?, 0, '2026-01-01')", "corners_1.jpg")
    status, headers, _ = _get(two_tenants.alice, "/api/ingest/image/corners_1.jpg")
    assert status == 302
    assert two_tenants.fetch_in_container(headers["Location"]) == b"corner"


def test_other_tenant_gets_404_for_the_same_name(two_tenants):
    _put(two_tenants, "alice", "ingest", "r2.jpg", b"alice-only")
    _ingest_row(two_tenants, "alice", "r2.jpg")
    status, headers, _ = _get(two_tenants.bobby, "/api/ingest/image/r2.jpg")
    assert status == 404 and headers["Location"] is None


def test_row_without_object_is_404(two_tenants):
    _ingest_row(two_tenants, "alice", "ghost.jpg")
    assert _get(two_tenants.alice, "/api/ingest/image/ghost.jpg")[0] == 404


@pytest.mark.parametrize("name", ["..", "a/b", "%2e%2e"])
def test_invalid_names_are_rejected(two_tenants, name):
    assert _get(two_tenants.alice, f"/api/ingest/image/{name}")[0] == 404
    assert _get(two_tenants.alice, f"/api/source-image/{name}")[0] == 404


def test_source_image_is_404_for_another_tenant_and_for_a_row_without_object(two_tenants):
    _put(two_tenants, "alice", "source", "s2.jpg", b"alice-source")
    two_tenants.sql("alice", "UPDATE collection SET source_image = ? WHERE id = (SELECT MIN(id) FROM collection)",
                    "s2.jpg")
    status, headers, _ = _get(two_tenants.bobby, "/api/source-image/s2.jpg")
    assert status == 404 and headers["Location"] is None
    two_tenants.sql("alice", "UPDATE collection SET source_image = ? WHERE id = (SELECT MIN(id) FROM collection)",
                    "ghost-source.jpg")
    assert _get(two_tenants.alice, "/api/source-image/ghost-source.jpg")[0] == 404


def test_redirect_is_not_cached_past_the_link(two_tenants):
    _put(two_tenants, "alice", "ingest", "r3.jpg", b"x")
    _ingest_row(two_tenants, "alice", "r3.jpg")
    _, headers, _ = _get(two_tenants.alice, "/api/ingest/image/r3.jpg")
    assert headers["Cache-Control"] == "private, max-age=240"
    assert re.search(r"X-Amz-Expires=300", headers["Location"])


def test_store_unreachable_is_503(two_tenants):
    _put(two_tenants, "alice", "ingest", "r4.jpg", b"x")
    _ingest_row(two_tenants, "alice", "r4.jpg")
    two_tenants._run("network", "disconnect", two_tenants.network, two_tenants.minio)
    try:
        status, headers, _ = _get(two_tenants.alice, "/api/ingest/image/r4.jpg")
    finally:
        two_tenants._run("network", "connect", two_tenants.network, two_tenants.minio)
    assert status == 503 and headers["Location"] is None


# --- /api/batches/<id>/cards lists the photos its cards were scanned from (sp-temy10) ---

_BATCH_UUID = "sp-temy10-batch"


@pytest.fixture
def alice_batch(two_tenants):
    """A corner batch of three alice cards (distinct names); `photos(a, b, c)` sets each card's
    source_image in name order. The rows are put back so the sweeps see alice's own data."""
    stack = two_tenants
    stack.sql("alice", "INSERT INTO batches (batch_uuid, name, batch_type, created_at) "
              "VALUES (?, 'sp-temy10', 'corner', '2026-01-01')", _BATCH_UUID)
    stack.sql("alice", "UPDATE collection SET batch_id = (SELECT id FROM batches WHERE batch_uuid = ?) "
              "WHERE id IN (SELECT MIN(id) FROM collection WHERE batch_id IS NULL "
              "GROUP BY card_name ORDER BY card_name LIMIT 3)", _BATCH_UUID)
    status, batches = stack.alice.get("/api/batches")
    batch_id = next(b["id"] for b in batches if b["batch_uuid"] == _BATCH_UUID)

    def photos(*names):
        for offset, name in enumerate(names):
            stack.sql("alice", "UPDATE collection SET source_image = ? WHERE id = (SELECT id FROM collection "
                      "WHERE batch_id = ? ORDER BY card_name, id LIMIT 1 OFFSET ?)", name, batch_id, offset)
        return batch_id

    yield photos
    stack.sql("alice", "UPDATE collection SET source_image = NULL, batch_id = NULL WHERE batch_id = ?", batch_id)
    stack.sql("alice", "DELETE FROM batches WHERE id = ?", batch_id)


def _photos(who, batch_id):
    status, body = who.get(f"/api/batches/{batch_id}/cards")
    assert status == 200, body
    return body["photos"]


def test_batch_cards_lists_its_photos(two_tenants, alice_batch):
    _put(two_tenants, "alice", "source", "scan-a.jpg", b"a")
    _put(two_tenants, "alice", "source", "scan-b.jpg", b"b")
    batch_id = alice_batch("scan-a.jpg", "scan-a.jpg", "scan-b.jpg")
    assert _photos(two_tenants.alice, batch_id) == ["scan-a.jpg", "scan-b.jpg"]


def test_batch_photos_skip_missing_objects_and_paths(two_tenants, alice_batch):
    _put(two_tenants, "alice", "source", "scan-c.jpg", b"c")
    batch_id = alice_batch("/Users/ryangantt/.mtgc/source_images/x.jpg", "scan-ghost.jpg", "scan-c.jpg")
    assert _photos(two_tenants.alice, batch_id) == ["scan-c.jpg"]


def test_batch_without_photos_has_empty_photos(two_tenants, alice_batch):
    batch_id = alice_batch()
    assert _photos(two_tenants.alice, batch_id) == []
