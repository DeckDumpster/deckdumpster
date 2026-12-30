"""`mtg tenant images-to-s3` against a real S3 server and a fixture MTGC_HOME (sp-tpgwpi)."""

import hashlib
import sqlite3
from contextlib import closing

import pytest

from mtg_collector.db import registry
from mtg_collector.tenancy import images, migrate_images, paths

MAC = "/Users/ryangantt/.mtgc/source_images"


@pytest.fixture
def env(s3_server, monkeypatch, tmp_path):
    from tests import s3_minio

    for k, v in s3_minio.aws_env(s3_server.endpoint, s3_server.bucket).items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    with closing(registry.open_registry()) as conn:
        tid = registry.create_tenant(conn, "alice@x.org")
    for kind in images.KINDS:
        for n in images.names(tid, kind):
            images.delete(tid, kind, n)
    return tid, tmp_path


def _db(tid):
    return sqlite3.connect(paths.tenant_db_file(tid))


def _insert(tid, *, ingest=(), lineage=(), source=()):
    with closing(_db(tid)) as c:
        for n in ingest:
            c.execute(
                "INSERT INTO ingest_images (filename, stored_name, md5, created_at, updated_at) VALUES (?,?,?,?,?)",
                (n, n, "m", "t", "t"))
        for i, p in enumerate(lineage):
            c.execute(
                "INSERT INTO ingest_cache (image_md5, image_path, ocr_result, created_at) VALUES (?,?,?,?)",
                (f"md{i}", p, "[]", "t"))
        for p in source:
            c.execute(
                "INSERT INTO collection (printing_id, finish, acquired_at, source, source_image) VALUES (?,?,?,?,?)",
                ("p", "nonfoil", "t", "photo", p))
        c.commit()


def _values(tid, table, col):
    with closing(_db(tid)) as c:
        return sorted(r[0] for r in c.execute(f"SELECT [{col}] FROM [{table}]"))


def _put(d, name, data):
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _stored_sha(tid, kind, name):
    with images.open_temp(tid, kind, name) as p:
        return hashlib.sha256(p.read_bytes()).hexdigest()


def _statuses(summary):
    return [line.split()[0] for line in summary.lines]



def test_legacy_layout_moves_rewrites_and_removes(env):
    tid, home = env
    shas = {
        ("ingest", "a.jpg"): _put(home / "ingest_images", "a.jpg", b"A"),
        ("source", "s.jpg"): _put(home / "source_images", "s.jpg", b"S"),
    }
    _insert(tid, ingest=["a.jpg"], lineage=[f"{home}/ingest_images/a.jpg"],
            source=[f"{home}/source_images/s.jpg"])
    summary = migrate_images.migrate("alice@x.org")
    assert summary.uploaded == 2
    assert _statuses(summary)[:2] == ["uploaded", "uploaded"]
    for (kind, name), sha in shas.items():
        assert _stored_sha(tid, kind, name) == sha
    assert _values(tid, "ingest_cache", "image_path") == ["a.jpg"]
    assert _values(tid, "collection", "source_image") == ["s.jpg"]
    assert not (home / "ingest_images").exists() and not (home / "source_images").exists()


def test_tenant_files_layout_moves_rewrites_and_removes(env):
    tid, home = env
    sha = _put(paths.tenant_ingest_dir(tid), "a.jpg", b"A")
    _put(paths.tenant_source_dir(tid), "s.jpg", b"S")
    _insert(tid, lineage=[f"{paths.tenant_ingest_dir(tid)}/a.jpg"],
            source=[f"{paths.tenant_source_dir(tid)}/s.jpg"])
    summary = migrate_images.migrate("alice@x.org")
    assert summary.uploaded == 2
    assert _stored_sha(tid, "ingest", "a.jpg") == sha
    assert _values(tid, "collection", "source_image") == ["s.jpg"]
    assert not paths.tenant_files_dir(tid).exists()


def test_missing_file_is_reported_by_name_and_its_rows_untouched(env):
    tid, _ = env
    _insert(tid, source=[f"{MAC}/x.jpg"])
    lines = []
    summary = migrate_images.migrate("alice@x.org", report=lines.append)
    assert summary.missing == 1
    assert any(ln.startswith("missing") and "source/x.jpg" in ln and "collection.source_image=1" in ln for ln in lines)
    assert _values(tid, "collection", "source_image") == [f"{MAC}/x.jpg"]


def test_extra_source_supplies_by_basename_and_is_not_deleted(env, tmp_path_factory):
    tid, _ = env
    extra = tmp_path_factory.mktemp("extra")
    sha = _put(extra, "x.jpg", b"X")
    _insert(tid, source=[f"{MAC}/x.jpg"])
    summary = migrate_images.migrate("alice@x.org", extra_source=extra)
    assert summary.uploaded == 1
    assert _stored_sha(tid, "source", "x.jpg") == sha
    assert _values(tid, "collection", "source_image") == ["x.jpg"]
    assert (extra / "x.jpg").read_bytes() == b"X"


def test_interrupted_run_resumes(env, monkeypatch):
    tid, home = env
    # Completion order is the pool's; width 1 pins it so the stop point is after exactly two files.
    real_many = images.put_many
    monkeypatch.setattr(images, "put_many", lambda t, items, **kw: real_many(t, items, width=1))
    for n in ("a.jpg", "b.jpg", "c.jpg"):
        _put(home / "ingest_images", n, n.encode())
    _insert(tid, lineage=[f"{home}/ingest_images/{n}" for n in ("a.jpg", "b.jpg", "c.jpg")])
    seen = []

    def stop_after_two(line):
        seen.append(line)
        if len(seen) == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        migrate_images.migrate("alice@x.org", report=stop_after_two)
    assert not (home / "ingest_images" / "a.jpg").exists()
    assert (home / "ingest_images" / "c.jpg").exists()
    stored = set(images.names(tid, "ingest"))
    for v in _values(tid, "ingest_cache", "image_path"):
        name = v.rsplit("/", 1)[-1]
        assert name in stored or (home / "ingest_images" / name).exists()
    second = migrate_images.migrate("alice@x.org")
    assert second.uploaded == 1
    assert images.names(tid, "ingest") == ["a.jpg", "b.jpg", "c.jpg"]
    assert _values(tid, "ingest_cache", "image_path") == ["a.jpg", "b.jpg", "c.jpg"]


def test_second_run_changes_nothing(env):
    tid, home = env
    _put(home / "ingest_images", "a.jpg", b"A")
    _insert(tid, lineage=[f"{home}/ingest_images/a.jpg"], source=[f"{MAC}/x.jpg"])
    first = migrate_images.migrate("alice@x.org")
    again = migrate_images.migrate("alice@x.org")
    assert again.uploaded == 0 and again.rows_rewritten == 0
    missing = [ln for ln in first.lines if ln.startswith("missing")]
    assert missing and missing == [ln for ln in again.lines if ln.startswith("missing")]


def test_conflict_is_left_alone(env):
    tid, home = env
    _put(home / "ingest_images", "a.jpg", b"LOCAL")
    images.put(tid, "ingest", "a.jpg", b"DIFFERENT")
    _insert(tid, lineage=[f"{home}/ingest_images/a.jpg"])
    summary = migrate_images.migrate("alice@x.org")
    assert summary.conflict == 1 and summary.uploaded == 0
    assert _values(tid, "ingest_cache", "image_path") == [f"{home}/ingest_images/a.jpg"]
    assert (home / "ingest_images" / "a.jpg").read_bytes() == b"LOCAL"
    assert _stored_sha(tid, "ingest", "a.jpg") == hashlib.sha256(b"DIFFERENT").hexdigest()


def test_dry_run_writes_nothing(env):
    tid, home = env
    _put(home / "ingest_images", "a.jpg", b"A")
    _insert(tid, lineage=[f"{home}/ingest_images/a.jpg"])
    db = paths.tenant_db_file(tid)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    summary = migrate_images.migrate("alice@x.org", dry_run=True)
    assert summary.uploaded == 1
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    assert (home / "ingest_images" / "a.jpg").exists()
    assert images.names(tid, "ingest") == []


def test_unreferenced_file_is_reported_and_left(env):
    tid, home = env
    _put(home / "source_images", "orphan.jpg", b"O")
    lines = []
    summary = migrate_images.migrate("alice@x.org", report=lines.append)
    assert summary.unreferenced == 1
    assert any(ln.startswith("unreferenced") and "source/orphan.jpg" in ln for ln in lines)
    assert (home / "source_images" / "orphan.jpg").exists()


def test_unclassified_and_invalid_values_are_reported_and_left(env):
    tid, _ = env
    _insert(tid, lineage=["/somewhere/else/a.jpg", "/x/ingest_images/.."])
    summary = migrate_images.migrate("alice@x.org")
    assert summary.unclassified == 1 and summary.invalid == 1
    assert _values(tid, "ingest_cache", "image_path") == ["/somewhere/else/a.jpg", "/x/ingest_images/.."]


def test_source_image_named_by_an_ingest_column_is_not_missing_on_the_second_run(env):
    tid, home = env
    _put(home / "source_images", "s.jpg", b"S")
    _insert(tid, lineage=[f"{home}/source_images/s.jpg"])
    migrate_images.migrate("alice@x.org")
    again = migrate_images.migrate("alice@x.org")
    assert again.missing == 0 and again.already_there == 1


def test_path_row_whose_basename_is_in_s3_but_has_no_local_file_stays_missing(env):
    tid, _ = env
    images.put(tid, "source", "x.jpg", b"someone else's")
    _insert(tid, source=[f"{MAC}/x.jpg"])
    summary = migrate_images.migrate("alice@x.org")
    assert summary.missing == 1 and summary.rows_rewritten == 0
    assert _values(tid, "collection", "source_image") == [f"{MAC}/x.jpg"]


def test_local_file_matching_the_stored_object_is_already_there_and_removed(env):
    tid, home = env
    _put(home / "ingest_images", "a.jpg", b"A")
    images.put(tid, "ingest", "a.jpg", b"A")
    _insert(tid, lineage=[f"{home}/ingest_images/a.jpg"])
    summary = migrate_images.migrate("alice@x.org")
    assert summary.already_there == 1 and summary.uploaded == 0
    assert _values(tid, "ingest_cache", "image_path") == ["a.jpg"]
    assert not (home / "ingest_images").exists()


def test_the_verb_prints_a_line_per_file_and_the_totals(env, capsys):
    from mtg_collector.cli import tenant_cmd

    tid, home = env
    _put(home / "ingest_images", "a.jpg", b"A")
    _insert(tid, lineage=[f"{home}/ingest_images/a.jpg"])
    args = type("A", (), {"account": "alice@x.org", "extra_source": None, "dry_run": False})()
    tenant_cmd.run_images_to_s3(args)
    out = capsys.readouterr().out
    assert "uploaded     ingest/a.jpg" in out and "1 uploaded" in out


def test_no_object_is_downloaded_to_verify(env, monkeypatch):
    tid, home = env
    d = home / "ingest_images"
    _put(d, "a.jpg", b"A")
    _put(d, "b.jpg", b"B")
    _put(d, "c.jpg", b"LOCAL")
    images.put(tid, "ingest", "b.jpg", b"B")
    images.put(tid, "ingest", "c.jpg", b"DIFFERENT")
    _insert(tid, ingest=["a.jpg", "b.jpg", "c.jpg"])

    def refuse(*a, **k):
        raise AssertionError("downloaded")

    monkeypatch.setattr(images, "open_temp", refuse)
    first = migrate_images.migrate("alice@x.org")
    assert (first.uploaded, first.already_there, first.conflict) == (1, 1, 1)
    second = migrate_images.migrate("alice@x.org")
    assert (second.uploaded, second.already_there, second.conflict, second.rows_rewritten) == (0, 2, 1, 0)


def test_an_upload_whose_etag_differs_keeps_rows_and_file(env, monkeypatch):
    tid, home = env
    _put(home / "ingest_images", "a.jpg", b"A")
    path = f"{home}/ingest_images/a.jpg"
    _insert(tid, lineage=[path])
    real_many = images.put_many

    def lying_put_many(*a, **k):
        for kind, name, _ in real_many(*a, **k):
            yield kind, name, "0" * 32

    monkeypatch.setattr(images, "put_many", lying_put_many)
    with pytest.raises(images.ImageStoreUnavailable):
        migrate_images.migrate("alice@x.org")
    assert _values(tid, "ingest_cache", "image_path") == [path]
    assert (home / "ingest_images" / "a.jpg").exists()
