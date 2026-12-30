"""tenancy/images.py against a real S3-compatible server (sp-3n6ee7).

Never a mock: versioning, conditional writes, listing and presigned GETs are the
behaviours the image store rests on. `s3_server` is the pinned MinIO.
"""

import hashlib
import threading
import time
import urllib.error
import urllib.request

import pytest

from mtg_collector.tenancy import images

A = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
B = "01BX5ZZKBKACTAV9WEVGEMMVRY"


@pytest.fixture(autouse=True)
def store(s3_server, monkeypatch):
    from tests import s3_minio

    for k, v in s3_minio.aws_env(s3_server.endpoint, s3_server.bucket).items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    # The server is shared by the session: every test starts with both tenants empty.
    for tenant in (A, B):
        for kind in images.KINDS:
            for name in images.names(tenant, kind):
                images.delete(tenant, kind, name)
    return s3_server


def test_put_then_open_temp_round_trips_bytes_and_removes_temp():
    images.put(A, "ingest", "rt.jpg", b"photo-bytes")
    with images.open_temp(A, "ingest", "rt.jpg") as local:
        assert local.read_bytes() == b"photo-bytes"
        assert local.name == "rt.jpg"
    assert not local.exists()
    assert not local.parent.exists()
    with pytest.raises(images.ImageMissing):
        with images.open_temp(A, "ingest", "absent.jpg"):
            pass


def test_link_fetches_the_bytes_over_http_and_expires():
    images.put(A, "ingest", "l.jpg", b"linked")
    assert urllib.request.urlopen(images.link(A, "ingest", "l.jpg"), timeout=10).read() == b"linked"
    short = images._presign(A, "ingest", "l.jpg", 1)
    time.sleep(2)  # the signature's own clock is the only thing to wait on
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(short, timeout=10)
    assert err.value.code == 403


def test_delete_removes_and_versioning_keeps_the_old_version(store):
    images.put(A, "ingest", "d.jpg", b"gone")
    assert images.exists(A, "ingest", "d.jpg")
    images.delete(A, "ingest", "d.jpg")
    assert not images.exists(A, "ingest", "d.jpg")
    key = f"tenant-files/{A}/ingest/d.jpg"
    versions = store.client.list_object_versions(Bucket=store.bucket, Prefix=key)
    assert len(versions.get("Versions", [])) == 1
    assert len(versions.get("DeleteMarkers", [])) == 1


def test_create_only_refuses_a_held_name():
    images.put(A, "ingest", "c.jpg", b"first", create_only=True)
    with pytest.raises(images.ImageExists):
        images.put(A, "ingest", "c.jpg", b"second", create_only=True)
    with images.open_temp(A, "ingest", "c.jpg") as local:
        assert local.read_bytes() == b"first"
    images.put(A, "ingest", "c.jpg", b"third")  # a plain put overwrites
    with images.open_temp(A, "ingest", "c.jpg") as local:
        assert local.read_bytes() == b"third"


def test_names_and_exists_see_one_tenant_only():
    images.put(A, "ingest", "n1.jpg", b"1")
    images.put(A, "ingest", "n2.jpg", b"2")
    images.put(A, "source", "s1.jpg", b"s")
    images.put(B, "ingest", "other.jpg", b"o")
    assert images.names(A, "ingest") == ["n1.jpg", "n2.jpg"]
    assert images.names(A, "source") == ["s1.jpg"]
    assert images.names(B, "ingest") == ["other.jpg"]
    assert images.exists(B, "ingest", "other.jpg")
    assert not images.exists(A, "ingest", "other.jpg")


def test_tenant_a_cannot_reach_tenant_b(store):
    images.put(A, "ingest", "x", b"alice@x.org")
    images.put(B, "ingest", "x", b"bobby")
    with images.open_temp(A, "ingest", "x") as local:
        assert local.read_bytes() == b"alice"
    assert f"/tenant-files/{A}/ingest/x" in images.link(A, "ingest", "x")
    assert B not in images.link(A, "ingest", "x")
    for bad in (f"../{B}/x", "a/b", "..", ""):
        for op in (
            lambda: images.put(A, "ingest", bad, b"x"),
            lambda: images.link(A, "ingest", bad),
            lambda: images.exists(A, "ingest", bad),
            lambda: images.delete(A, "ingest", bad),
            lambda: images.open_temp(A, "ingest", bad).__enter__(),
        ):
            with pytest.raises(ValueError):
                op()
    images.delete(A, "ingest", "x")
    assert images.exists(B, "ingest", "x")


def test_missing_bucket_config_refuses_by_name(monkeypatch):
    monkeypatch.delenv("MTGC_LAKE_S3_BUCKET")
    with pytest.raises(images.ImageStoreUnavailable, match="MTGC_LAKE_S3_BUCKET"):
        images.put(A, "ingest", "a.jpg", b"x")


def test_unreachable_s3_raises_image_store_unavailable(monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:1")
    with pytest.raises(images.ImageStoreUnavailable):
        images.put(A, "ingest", "a.jpg", b"x")


def test_purging_a_tenant_deletes_its_prefix_and_only_its_prefix(tmp_path, monkeypatch):
    from mtg_collector.db import registry
    from mtg_collector.tenancy import keycrypt

    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MASTER_KEY", keycrypt.generate_master_key())
    reg = registry.open_registry()
    gone = registry.create_tenant(reg, "alice@x.org")
    kept = registry.create_tenant(reg, "bobby@x.org")
    for tenant in (gone, kept):
        images.put(tenant, "ingest", "i.jpg", b"i")
        images.put(tenant, "source", "s.jpg", b"s")
    registry.detach_tenant(reg, "alice@x.org")
    registry.purge_tenant(reg, "alice@x.org")
    reg.close()
    assert images.names(gone, "ingest") == [] and images.names(gone, "source") == []
    assert images.names(kept, "ingest") == ["i.jpg"] and images.names(kept, "source") == ["s.jpg"]


def test_cli_tenant_purge_deletes_the_prefix(tmp_path, monkeypatch):
    import subprocess
    import sys

    from mtg_collector.db import registry
    from mtg_collector.tenancy import keycrypt

    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MASTER_KEY", keycrypt.generate_master_key())
    reg = registry.open_registry()
    tenant = registry.create_tenant(reg, "carol@x.org")
    registry.detach_tenant(reg, "carol@x.org")
    reg.close()
    images.put(tenant, "ingest", "i.jpg", b"i")
    images.put(tenant, "source", "s.jpg", b"s")
    out = subprocess.run(
        [sys.executable, "-m", "mtg_collector", "tenant", "purge", "carol@x.org", "--confirm", "carol@x.org"],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert images.names(tenant, "ingest") == [] and images.names(tenant, "source") == []


def test_put_returns_the_md5_etag_and_etag_reads_it_back():
    import hashlib

    want = hashlib.md5(b"etag-bytes").hexdigest()
    assert images.put(A, "ingest", "e.jpg", b"etag-bytes") == want
    assert images.etag(A, "ingest", "e.jpg") == want
    assert images.etag(A, "ingest", "absent.jpg") is None


def test_put_many_keeps_several_puts_in_flight(monkeypatch):
    real_client = images._client
    lock = threading.Lock()
    gate = threading.Event()
    state = {"now": 0, "peak": 0}

    def counting_client(width=None):
        client = real_client(width)
        real_put = client.put_object

        def put_object(**kw):
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
                if state["now"] >= 4:
                    gate.set()
            gate.wait(10)  # held open until four are in flight together
            try:
                return real_put(**kw)
            finally:
                with lock:
                    state["now"] -= 1

        client.put_object = put_object
        return client

    monkeypatch.setattr(images, "_client", counting_client)
    bodies = {f"m{i}.jpg": f"body-{i}".encode() for i in range(8)}
    items = [("ingest", n, b) for n, b in bodies.items()]
    got = list(images.put_many(A, items, width=4))
    assert state["peak"] == 4
    assert sorted(n for _, n, _ in got) == sorted(bodies)
    for kind, name, tag in got:
        assert tag == hashlib.md5(bodies[name]).hexdigest()
