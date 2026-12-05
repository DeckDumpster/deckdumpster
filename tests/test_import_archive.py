"""`mtg tenant import-archive` (sp-uoenuj): a hand-built archive through a scratch multi-tenant home.

The archive is built here to the documented format, not by the export script.
"""

import hashlib
import io
import json
import os
import sqlite3
import tarfile
from pathlib import Path

import pytest

from mtg_collector.db import registry
from mtg_collector.tenancy import archive, keycrypt, paths

SRC_HOME = "/home/friend/.mtgc"
FILES = {
    "images/ingest_images/a.jpg": b"ingest-bytes",
    "images/source_images/b_1234.jpg": b"source-bytes",
}


@pytest.fixture(autouse=True)
def fake_image_store(monkeypatch):
    """An in-memory image store: these cases are not about S3 (tests/integration/test_import_archive_s3.py is)."""
    from mtg_collector.tenancy import images

    held = {}
    monkeypatch.setattr(images, "put", lambda t, k, n, data, **kw: held.__setitem__((t, k, n), Path(data).read_bytes()))

    def put_many(t, items, **kw):
        for k, n, data in items:
            held[(t, k, n)] = bytes(data)
            yield k, n, "etag"

    monkeypatch.setattr(images, "put_many", put_many)
    monkeypatch.setattr(images, "names", lambda t, k: sorted(n for (tt, kk, n) in held if (tt, kk) == (t, k)))
    monkeypatch.setattr(images, "delete", lambda t, k, n: held.pop((t, k, n), None))
    return held


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("MTGC_HOME", str(h))
    monkeypatch.delenv("MTGC_DB", raising=False)
    monkeypatch.setenv("MTGC_MASTER_KEY", keycrypt.generate_master_key())
    return h


def _db(path, source_image):
    from mtg_collector.db.schema import init_db, rebuild_fts, refresh_latest_prices

    c = sqlite3.connect(path)
    init_db(c)
    c.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test')")
    c.execute("INSERT INTO cards (oracle_id, name, type_line) VALUES ('o1', 'Alpha', 'Instant')")
    c.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity) "
              "VALUES ('p1', 'o1', 'tst', '1', 'R')")
    refresh_latest_prices(c)
    rebuild_fts(c)
    c.execute("INSERT INTO collection (printing_id, finish, condition, status, acquired_at, source, source_image, card_name) "
              "VALUES ('p1', 'nonfoil', 'Near Mint', 'owned', '2025-01-01T00:00:00.000Z', 'test', ?, 'Alpha')",
              (source_image,))
    c.execute("INSERT INTO ingest_images (filename, stored_name, md5, status, created_at, updated_at) "
              "VALUES ('a.jpg', 'a.jpg', 'x', 'DONE', 'n', 'n')")
    c.execute("INSERT INTO ingest_cache (image_md5, image_path, ocr_result, created_at) VALUES ('m1', '', '[]', 'n')")
    c.execute("INSERT INTO ingest_lineage (collection_id, image_md5, image_path, card_index, created_at) "
              "VALUES (1, 'x', ?, 0, 'n')", (f"{SRC_HOME}/ingest_images/a.jpg",))
    c.commit()
    c.close()


def _counts(path):
    c = sqlite3.connect(path)
    names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    out = {n: c.execute(f"SELECT COUNT(*) FROM [{n}]").fetchone()[0] for n in names}
    c.close()
    return out


def _build(tmp_path, *, tamper=False, stray_path=None):
    work = tmp_path / "build"
    work.mkdir()
    db = str(work / "collection.sqlite")
    _db(db, stray_path or f"{SRC_HOME}/source_images/b_1234.jpg")
    manifest = {
        "format": 1, "exported_at": "2026-10-20T00:00:00Z", "mtgc_home": SRC_HOME,
        "schema_version": 1, "commit": None, "row_counts": _counts(db),
        "files": [{"path": p, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()} for p, b in FILES.items()],
        "database": {"size": os.path.getsize(db), "sha256": hashlib.sha256(open(db, "rb").read()).hexdigest()},
        "export_adjustments": [{
            "table": "ingest_cache", "key": "m1", "column": "image_path",
            "original_path": f"{SRC_HOME}/ingest_images/gone.jpg", "exported_path": "",
            "reason": "missing unreferenced image"}],
    }
    out = tmp_path / "deckdumpster-export-host-20261020T000000Z.tar.gz"
    with tarfile.open(out, "w:gz") as tf:
        def add(name, data):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        add("manifest.json", json.dumps(manifest).encode())
        add("collection.sqlite", open(db, "rb").read())
        for p, b in FILES.items():
            add(p, b + b"!" if tamper and p.endswith("a.jpg") else b)
    return str(out)


def _tenants():
    c = registry.open_registry()
    try:
        return [r["handle"] for r in registry.list_tenants(c) if registry.state(r) == "active"]
    finally:
        c.close()


def test_import_rewrites_paths_to_bare_names_and_binds_the_identity(home, tmp_path):
    dbid = archive.import_archive(_build(tmp_path), "friend", "Friend@Example.com")
    c = sqlite3.connect(paths.tenant_db_file(dbid))
    (src,) = c.execute("SELECT source_image FROM collection").fetchone()
    (lin,) = c.execute("SELECT image_path FROM ingest_lineage").fetchone()
    c.close()
    assert (src, lin) == ("b_1234.jpg", "a.jpg")
    r = registry.open_registry()
    assert registry.resolve_identity(r, "friend@example.com") == dbid
    r.close()


def test_a_tampered_file_fails_the_hash_check_and_leaves_no_active_tenant(home, tmp_path):
    with pytest.raises(archive.ArchiveError, match="hash check"):
        archive.import_archive(_build(tmp_path, tamper=True), "friend", "f@example.com")
    assert _tenants() == []


def test_a_path_naming_a_file_not_in_the_archive_is_refused(home, tmp_path):
    with pytest.raises(archive.ArchiveError, match="not in the archive"):
        archive.import_archive(
            _build(tmp_path, stray_path=f"{SRC_HOME}/source_images/missing.jpg"), "friend", "f@example.com")
    assert _tenants() == []


def test_dry_run_leaves_production_untouched(home, tmp_path, fake_image_store):
    before = sorted(p.name for p in home.rglob("*"))
    archive.import_archive(_build(tmp_path), "friend", "f@example.com", dry_run=True)
    assert _tenants() == []
    assert not (home / "tenant-files").exists()
    assert fake_image_store == {}
    assert [n for n in sorted(p.name for p in home.rglob("*")) if not n.startswith("registry")] == \
        [n for n in before if not n.startswith("registry")]


# --- reduce-archive (sp-gy0o1o) -----------------------------------------

def _shared(home, *, with_p1=True):
    from mtg_collector.db.schema import init_db, rebuild_fts, refresh_latest_prices

    c = sqlite3.connect(home / paths.SHARED_FILE)
    init_db(c)
    c.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test')")
    c.execute("INSERT INTO cards (oracle_id, name, type_line) VALUES ('o1', 'Alpha', 'Instant')")
    c.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity) "
              "VALUES (?, 'o1', 'tst', ?, 'R')", ("p1" if with_p1 else "p2", "1" if with_p1 else "2"))
    refresh_latest_prices(c)
    rebuild_fts(c)
    c.commit()
    c.close()


def _reduce(tmp_path, **kw):
    return archive.reduce_archive(_build(tmp_path), tmp_path / "out", **kw)


def _alter(src, member, dst):
    """Copy a tarball with one byte of `member` changed."""
    with tarfile.open(src) as tin, tarfile.open(dst, "w:gz") as tout:
        for m in tin:
            data = tin.extractfile(m).read()
            if m.name == member:
                data = data[:-1] + bytes([data[-1] ^ 1])
            tout.addfile(m, io.BytesIO(data))
    return str(dst)


def _manifest(path):
    with tarfile.open(path) as tf:
        return json.load(tf.extractfile("manifest.json"))


def test_a_reduced_archive_imports_with_the_original_tenant_counts(home, tmp_path):
    full = _build(tmp_path)
    original = _manifest(full)
    reduced = archive.reduce_archive(full, tmp_path / "out")
    _shared(home)
    dbid = archive.import_archive(str(reduced), "friend", "f@example.com")
    got = _counts(paths.tenant_db_file(dbid))
    for t, n in original["row_counts"].items():
        if t in got and t != "schema_version":
            assert got[t] == n, t
    c = sqlite3.connect(paths.tenant_db_file(dbid))
    (src,) = c.execute("SELECT source_image FROM collection").fetchone()
    (stored,) = c.execute("SELECT stored_name FROM ingest_images").fetchone()
    (cached,) = c.execute("SELECT image_path FROM ingest_cache").fetchone()
    c.close()
    assert (src, stored, cached) == ("b_1234.jpg", "a.jpg", "")
    m = _manifest(reduced)
    assert m["reduced_from"]["sha256"] == hashlib.sha256(open(full, "rb").read()).hexdigest()
    assert m["reduced_from"]["export_adjustments"] == original["export_adjustments"]
    with tarfile.open(reduced) as tf:
        tf.extract("collection.sqlite", tmp_path / "x")
    assert "printings" not in _counts(tmp_path / "x" / "collection.sqlite")


def test_a_reduced_archive_with_a_tampered_image_is_refused(home, tmp_path):
    bad = _alter(_reduce(tmp_path), "images/ingest_images/a.jpg", tmp_path / "bad.tar.gz")
    _shared(home)
    with pytest.raises(archive.ArchiveError, match="hash check"):
        archive.import_archive(bad, "friend", "f@example.com")
    assert _tenants() == []


def test_a_reduced_archive_with_a_tampered_database_is_refused(home, tmp_path):
    bad = _alter(_reduce(tmp_path), "collection.sqlite", tmp_path / "bad.tar.gz")
    _shared(home)
    with pytest.raises(archive.ArchiveError, match="hash check"):
        archive.import_archive(bad, "friend", "f@example.com")
    assert _tenants() == []


def test_reduce_needs_no_install(tmp_path, monkeypatch):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path / "nowhere"))
    monkeypatch.delenv("MTGC_DB", raising=False)
    full = _build(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    archive.reduce_archive(full, out, dry_run=True)
    assert list(out.iterdir()) == []
    archive.reduce_archive(full, out)
    assert [p.name for p in out.iterdir()] == [
        "deckdumpster-export-host-20261020T000000Z-reduced.tar.gz"]
    assert not (tmp_path / "nowhere").exists()


def test_a_collection_row_whose_printing_the_instance_lacks_is_refused(home, tmp_path):
    reduced = _reduce(tmp_path)
    _shared(home, with_p1=False)
    with pytest.raises(archive.ArchiveError, match=r"1 collection rows.*p1.*nothing was written"):
        archive.import_archive(str(reduced), "friend", "f@example.com")
    assert _tenants() == []


def test_the_reduce_verb_runs_in_process(tmp_path, capsys):
    import argparse

    from mtg_collector.cli import tenant_cmd

    full = _build(tmp_path)
    ap = argparse.ArgumentParser()
    tenant_cmd.register(ap.add_subparsers())
    a = ap.parse_args(["tenant", "reduce-archive", full, "--out", str(tmp_path / "o")])
    a.func(a)
    assert (tmp_path / "o" / "deckdumpster-export-host-20261020T000000Z-reduced.tar.gz").is_file()
    a = ap.parse_args(["tenant", "reduce-archive", str(tmp_path / "nope.tar.gz"), "--out", str(tmp_path / "o")])
    with pytest.raises(SystemExit) as e:
        a.func(a)
    assert e.value.code == 1
    assert "error:" in capsys.readouterr().err


# --- space and image placement (sp-ucr86t) ------------------------------

def test_a_short_volume_is_refused_before_anything_is_written(home, tmp_path, monkeypatch):
    arc = _build(tmp_path)
    need = archive.required_bytes(arc)
    monkeypatch.setattr(archive.shutil, "disk_usage",
                        lambda _p: type("U", (), {"free": need - 1})())
    with pytest.raises(archive.ArchiveError, match="nothing was written"):
        archive.import_archive(arc, "friend", "f@example.com")
    assert not list(home.glob("import-archive-*"))
    assert _tenants() == []


def test_required_bytes_counts_the_database_only(home, tmp_path):
    from mtg_collector.tenancy import upgrade

    arc = _build(tmp_path)
    with tarfile.open(arc) as tf:
        db = tf.getmember("collection.sqlite").size
    assert archive.required_bytes(arc) == db + upgrade.database_share(db, db)


def test_a_short_scratch_volume_refuses_a_dry_run_too(home, tmp_path, monkeypatch):
    arc = _build(tmp_path)
    seen = []

    def usage(p):
        seen.append(p)
        return type("U", (), {"free": 0})()
    monkeypatch.setattr(archive.shutil, "disk_usage", usage)
    with pytest.raises(archive.ArchiveError, match="nothing was written"):
        archive.import_archive(arc, "friend", "f@example.com", dry_run=True)
    assert seen == [__import__("tempfile").gettempdir()]


def test_required_bytes_names_a_first_member_that_is_not_the_manifest(tmp_path):
    out = tmp_path / "bad.tar.gz"
    with tarfile.open(out, "w:gz") as tf:
        ti = tarfile.TarInfo("collection.sqlite")
        tf.addfile(ti, io.BytesIO(b""))
    with pytest.raises(archive.ArchiveError, match="collection.sqlite"):
        archive.required_bytes(str(out))
    junk = tmp_path / "junk.tar.gz"
    junk.write_bytes(b"not a tar")
    with pytest.raises(archive.ArchiveError, match="not a readable"):
        archive.required_bytes(str(junk))


# --- the image pass (sp-mvnl9w) -----------------------------------------

def _rewritten(src, dst, *, extra=(), drop=()):
    """Copy a tarball, adding members (name, bytes) and dropping names."""
    with tarfile.open(src) as tin, tarfile.open(dst, "w:gz") as tout:
        for m in tin:
            if m.name in drop:
                continue
            tout.addfile(m, io.BytesIO(tin.extractfile(m).read()))
        for name, data in extra:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tout.addfile(ti, io.BytesIO(data))
    return str(dst)


def test_a_dry_run_still_verifies_every_image_and_puts_none(home, tmp_path, fake_image_store):
    bad = _alter(_build(tmp_path), "images/ingest_images/a.jpg", tmp_path / "bad.tar.gz")
    with pytest.raises(archive.ArchiveError, match="hash check"):
        archive.import_archive(bad, "friend", "f@example.com", dry_run=True)
    assert fake_image_store == {}


def test_an_image_member_the_manifest_does_not_list_is_refused(home, tmp_path):
    arc = _rewritten(_build(tmp_path), tmp_path / "x.tar.gz", extra=[("images/ingest_images/extra.jpg", b"?")])
    with pytest.raises(archive.ArchiveError, match="does not list"):
        archive.import_archive(arc, "friend", "f@example.com")
    assert _tenants() == []


def test_a_duplicate_image_member_is_refused(home, tmp_path):
    arc = _rewritten(_build(tmp_path), tmp_path / "x.tar.gz",
                     extra=[("images/ingest_images/a.jpg", FILES["images/ingest_images/a.jpg"])])
    with pytest.raises(archive.ArchiveError, match="twice"):
        archive.import_archive(arc, "friend", "f@example.com")
    assert _tenants() == []


def test_a_manifest_image_the_archive_lacks_is_refused(home, tmp_path):
    arc = _rewritten(_build(tmp_path), tmp_path / "x.tar.gz", drop=["images/source_images/b_1234.jpg"])
    with pytest.raises(archive.ArchiveError, match="does not hold it"):
        archive.import_archive(arc, "friend", "f@example.com")
    assert _tenants() == []


def test_an_imported_tenant_has_active_lake_key_state_and_ships(home, tmp_path):
    from mtg_collector.lake import keys, shipper

    dbid = archive.import_archive(_build(tmp_path), "friend", "f@example.com")
    reg = registry.open_registry()
    try:
        assert keys.state(reg, dbid) == "active"
        lines = []
        state = shipper.open_state(":memory:")
        zone = shipper.Zone(str(tmp_path / "zone"))

        def open_tenant(i):
            from mtg_collector.db.connection import open_connection
            return open_connection(str(paths.tenant_db_file(i)), str(paths.shared_file()))

        rc = shipper.run_all(reg, state, zone, master=os.urandom(32), open_tenant=open_tenant,
                             as_of="2026-12-05", out=lines.append)
        assert rc == 0, lines
        assert not any("KeyUnregistered" in x or "no lake key" in x for x in lines)
    finally:
        reg.close()


def test_a_refused_import_leaves_no_active_key_state(home, tmp_path):
    with pytest.raises(archive.ArchiveError, match="not in the archive"):
        archive.import_archive(
            _build(tmp_path, stray_path=f"{SRC_HOME}/source_images/missing.jpg"), "friend", "f@example.com")
    reg = registry.open_registry()
    try:
        assert reg.execute("SELECT count(*) FROM lake_tenant_key WHERE state = 'active'").fetchone()[0] == 0
    finally:
        reg.close()
