"""`mtg tenant import-archive` streams images into S3 (sp-mvnl9w), against a real S3 server."""

import hashlib
import io
import json
import sqlite3
import tarfile
from pathlib import Path

import pytest

from mtg_collector.db import registry
from mtg_collector.tenancy import archive, images, keycrypt, paths
from tests.test_import_archive import FILES, _alter, _build, _tenants

KINDS = {"images/ingest_images/a.jpg": ("ingest", "a.jpg"), "images/source_images/b_1234.jpg": ("source", "b_1234.jpg")}


@pytest.fixture(autouse=True)
def store(s3_server, tmp_path, monkeypatch):
    from tests import s3_minio

    for k, v in s3_minio.aws_env(s3_server.endpoint, s3_server.bucket).items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MTGC_HOME", str(home))
    monkeypatch.delenv("MTGC_DB", raising=False)
    monkeypatch.setenv("MTGC_MASTER_KEY", keycrypt.generate_master_key())
    return home


def _bucket_keys(s3):
    pages = s3.client.get_paginator("list_objects_v2").paginate(Bucket=s3.bucket)
    return sorted(o["Key"] for p in pages for o in p.get("Contents", []))


def test_import_puts_every_image_and_writes_no_local_image(s3_server, store, tmp_path):
    dbid = archive.import_archive(_build(tmp_path), "friend", "f@example.com")
    for member, (kind, name) in KINDS.items():
        body = s3_server.client.get_object(Bucket=s3_server.bucket, Key=f"tenant-files/{dbid}/{kind}/{name}")["Body"].read()
        assert body == FILES[member]
        assert images.exists(dbid, kind, name)
    assert not (store / "tenant-files").exists()
    c = sqlite3.connect(paths.tenant_db_file(dbid))
    assert c.execute("SELECT source_image FROM collection").fetchone() == ("b_1234.jpg",)
    assert c.execute("SELECT image_path FROM ingest_lineage").fetchone() == ("a.jpg",)
    assert c.execute("SELECT stored_name FROM ingest_images").fetchone() == ("a.jpg",)
    c.close()


def test_import_writes_no_image_to_local_disk(store, tmp_path, s3_server, monkeypatch):
    held = []
    real = images.put_many

    def spy(tenant_id, items, **kw):
        def watch():
            for kind, name, data in items:
                held.append(data)
                yield kind, name, data

        return real(tenant_id, watch(), **kw)

    monkeypatch.setattr(images, "put_many", spy)
    dbid = archive.import_archive(_build(tmp_path), "friend", "f@example.com")
    assert len(held) == len(FILES)
    assert all(type(d) is bytes for d in held)
    assert not (store / "tenant-files").exists()
    assert [p for p in store.rglob("*") if p.is_file() and p.suffix == ".jpg"] == []
    for member, (kind, name) in KINDS.items():
        body = s3_server.client.get_object(Bucket=s3_server.bucket, Key=f"tenant-files/{dbid}/{kind}/{name}")["Body"].read()
        assert body == FILES[member]


def test_a_hash_mismatch_purges_the_tenant_and_its_objects(store, tmp_path, s3_server):
    bad = _alter(_build(tmp_path), "images/source_images/b_1234.jpg", tmp_path / "bad.tar.gz")
    before = _bucket_keys(s3_server)
    with pytest.raises(archive.ArchiveError, match="hash check"):
        archive.import_archive(bad, "friend", "f@example.com")
    assert _tenants() == []
    assert _bucket_keys(s3_server) == before
    c = registry.open_registry()
    try:
        (row,) = c.execute("SELECT database_id, purged_at FROM user").fetchall()
    finally:
        c.close()
    assert row["purged_at"] is not None
    for kind in images.KINDS:
        assert images.names(row["database_id"], kind) == []


def test_dry_run_puts_nothing(store, tmp_path, s3_server):
    before = _bucket_keys(s3_server)
    archive.import_archive(_build(tmp_path), "friend", "f@example.com", dry_run=True)
    assert _bucket_keys(s3_server) == before
    assert _tenants() == []


def test_nested_image_path_is_refused_by_name(store, tmp_path, s3_server):
    src = _build(tmp_path)
    out = tmp_path / "nested.tar.gz"
    with tarfile.open(src) as tin, tarfile.open(out, "w:gz") as tout:
        for m in tin:
            data = tin.extractfile(m).read()
            if m.name == "manifest.json":
                mf = json.loads(data)
                mf["files"].append({"path": "images/ingest_images/sub/c.jpg", "size": 1,
                                    "sha256": hashlib.sha256(b"x").hexdigest()})
                data = json.dumps(mf).encode()
                m.size = len(data)
            tout.addfile(m, io.BytesIO(data))
    before = _bucket_keys(s3_server)
    with pytest.raises(archive.ArchiveError, match="images/ingest_images/sub/c.jpg"):
        archive.import_archive(str(out), "friend", "f@example.com")
    assert _bucket_keys(s3_server) == before
    assert _tenants() == []
