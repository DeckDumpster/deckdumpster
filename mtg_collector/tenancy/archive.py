"""Importing an export-install archive as a new tenant (sp-uoenuj).

The archive is one `deckdumpster-export-<host>-<UTC>.tar.gz` holding
`manifest.json`, `collection.sqlite` and `images/{ingest_images,source_images}/`.
The database goes through `upgrade.migrate_legacy` (never writes its source,
refuses a busy file, checks space, compares `collection_digest`); this module
adds the manifest and hash checks, the streaming of each image into the
tenant's S3 prefix (sp-mvnl9w), the rewrite of stored absolute paths to bare
filenames, and the final count comparison. Nothing outside the new tenant
is touched; a failure after the tenant exists detaches and purges it.
"""

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Callable

from mtg_collector.db import registry
from mtg_collector.db.registry import RegistryError
from mtg_collector.db.schema import SHARED_TABLES, SHARED_VIEWS, SHARED_VIRTUAL
from mtg_collector.tenancy import paths, upgrade

FORMAT = 1
GIB = 1 << 30
IMAGE_DIRS = ("ingest_images", "source_images")
# (table, column) pairs that hold an absolute path under the source's $MTGC_HOME
PATH_COLUMNS = (
    ("collection", "source_image"),
    ("ingest_cache", "image_path"),
    ("ingest_lineage", "image_path"),
)


class ArchiveError(RegistryError):
    pass


def _nothing(_line: str) -> None:
    pass


def _sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _open(archive: str):
    try:
        return tarfile.open(archive, "r:gz")
    except (tarfile.TarError, OSError) as exc:
        raise ArchiveError(f"{archive} is not a readable .tar.gz: {exc}") from exc


def _safe_members(tf, root: Path):
    """Every regular-file member of `tf`, refusing one that is not a plain relative file."""
    root = root.resolve()
    for m in tf:
        if m.isdir():
            continue
        parts = Path(m.name).parts
        if not m.isreg() or Path(m.name).is_absolute() or ".." in parts:
            raise ArchiveError(f"archive member {m.name!r} is not a plain relative file")
        if root not in (root / m.name).resolve().parents:
            raise ArchiveError(f"archive member {m.name!r} escapes the archive")
        yield m


def _write_member(tf, m, root: Path) -> None:
    target = root / m.name
    target.parent.mkdir(parents=True, exist_ok=True)
    with tf.extractfile(m) as src, open(target, "wb") as out:
        shutil.copyfileobj(src, out)


def extract(archive: str, dest: Path, *, images: bool = True) -> dict:
    """Unpack `archive` into the empty `dest`, regular files only, and return the verified manifest.

    `images=False` writes only manifest.json and collection.sqlite: the images
    are read member by member in a second pass (`_put_images`), so no unpacked
    copy of them is ever held. Every member is still checked for safety.
    """
    with _open(archive) as tf:
        for m in _safe_members(tf, dest):
            if images or m.name in ("manifest.json", "collection.sqlite"):
                _write_member(tf, m, dest)
    return verify(dest, images=images)


def _image_entries(manifest: dict) -> dict:
    """{path: manifest entry}, refusing a path no S3 name can hold."""
    entries = {}
    for f in manifest["files"]:
        rel = f["path"]
        parts = Path(rel).parts
        if len(parts) < 3 or parts[0] != "images" or parts[1] not in IMAGE_DIRS or ".." in parts:
            raise ArchiveError(f"manifest lists {rel!r}, outside images/{{{','.join(IMAGE_DIRS)}}}/")
        if len(parts) > 3:
            raise ArchiveError(
                f"manifest lists {rel!r}, nested below images/{parts[1]}/; an image is stored under one plain filename")
        entries[rel] = f
    return entries


def verify(root: Path, *, images: bool = True) -> dict:
    mpath = root / "manifest.json"
    if not mpath.is_file():
        raise ArchiveError("archive has no manifest.json")
    manifest = json.loads(mpath.read_text())
    if manifest.get("format") != FORMAT:
        raise ArchiveError(f"manifest format {manifest.get('format')!r}, this importer reads {FORMAT}")
    for key in ("mtgc_home", "schema_version", "row_counts", "files"):
        if key not in manifest:
            raise ArchiveError(f"manifest has no {key!r}")
    dbfile = root / "collection.sqlite"
    if not dbfile.is_file():
        raise ArchiveError("archive has no collection.sqlite")
    if "database" in manifest:
        want = manifest["database"]
        if dbfile.stat().st_size != want["size"] or _sha256(dbfile) != want["sha256"]:
            raise ArchiveError("collection.sqlite fails its manifest hash check; the archive was altered or damaged")
    listed = _image_entries(manifest)
    if not images:
        return manifest
    for rel, f in listed.items():
        p = root / rel
        if not p.is_file():
            raise ArchiveError(f"manifest lists {rel} but the archive does not hold it")
        if p.stat().st_size != f["size"] or _sha256(p) != f["sha256"]:
            raise ArchiveError(f"{rel} fails its manifest hash check; the archive was altered or damaged")
    on_disk = {
        p.relative_to(root).as_posix() for p in (root / "images").rglob("*") if p.is_file()
    } if (root / "images").is_dir() else set()
    extra = on_disk - set(listed)
    if extra:
        raise ArchiveError(f"archive holds files the manifest does not list: {sorted(extra)[:3]}")
    return manifest


def _plan_rewrites(db: str, mtgc_home: str, listed: set) -> dict:
    """{(table, column): [(old, relative image path)]} for every stored path under mtgc_home.

    Refuses a path that names a file the archive does not hold, or a place
    under mtgc_home that is not one of the two image directories.
    """
    prefix = mtgc_home.rstrip("/") + "/"
    plan = {}
    conn = sqlite3.connect(f"file:{os.path.abspath(db)}?mode=ro", uri=True)
    with closing(conn):
        for table, col in PATH_COLUMNS:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            olds = [r[0] for r in conn.execute(
                f"SELECT DISTINCT [{col}] FROM [{table}] WHERE [{col}] LIKE ? ESCAPE '\\'",
                (prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",))]
            for old in olds:
                rel = "images/" + old[len(prefix):]
                if old[len(prefix):].split("/", 1)[0] not in IMAGE_DIRS:
                    raise ArchiveError(f"{table}.{col} names {old}, which is not under {prefix}{{{','.join(IMAGE_DIRS)}}}")
                if rel not in listed:
                    raise ArchiveError(f"{table}.{col} names {old}, which is not in the archive")
                plan.setdefault((table, col), []).append((old, rel))
    return plan


def _put_images(archive: str, manifest: dict, database_id: str, tmp: Path, *, dry_run: bool) -> int:
    """Second pass: read each image member into memory, check it against the manifest, put it.

    No image touches local disk. Members feed `images.put_many` through a generator, so
    a failed check stops the feed and raises. Dry-run reads and checks every member and
    puts none. Returns the number of images that passed.
    """
    from mtg_collector.tenancy import images

    entries = _image_entries(manifest)
    seen = set()

    def read_members():
        with _open(archive) as tf:
            for m in _safe_members(tf, tmp):
                if not m.name.startswith("images/"):
                    continue
                want = entries.get(m.name)
                if want is None:
                    raise ArchiveError(f"archive holds files the manifest does not list: {[m.name]}")
                if m.name in seen:
                    raise ArchiveError(f"archive holds {m.name} twice")
                seen.add(m.name)
                h = hashlib.sha256()
                chunks = []
                with tf.extractfile(m) as src:
                    for chunk in iter(lambda: src.read(1 << 20), b""):
                        h.update(chunk)
                        chunks.append(chunk)
                data = b"".join(chunks)
                if len(data) != want["size"] or h.hexdigest() != want["sha256"]:
                    raise ArchiveError(f"{m.name} fails its manifest hash check; the archive was altered or damaged")
                _, image_dir, name = Path(m.name).parts
                yield "ingest" if image_dir == "ingest_images" else "source", name, data

    if dry_run:
        for _ in read_members():
            pass
    else:
        for _ in images.put_many(database_id, read_members()):
            pass
    for rel in entries:
        if rel not in seen:
            raise ArchiveError(f"manifest lists {rel} but the archive does not hold it")
    return len(seen)


def required_bytes(archive: str) -> int:
    """What importing `archive` writes locally, read from its first two members without unpacking:
    the database and the migration's share for it. Images go straight to S3 and never touch local disk."""
    try:
        tf = tarfile.open(archive, "r:gz")
    except (tarfile.TarError, OSError) as exc:
        raise ArchiveError(f"{archive} is not a readable .tar.gz: {exc}") from exc
    with tf:
        first = tf.next()
        if first is None or first.name != "manifest.json":
            raise ArchiveError(f"archive's first member is {first.name if first else 'nothing'!r}, not manifest.json")
        manifest = json.load(tf.extractfile(first))
        second = tf.next()
        if second is None or second.name != "collection.sqlite":
            raise ArchiveError(f"archive's second member is {second.name if second else 'nothing'!r}, not collection.sqlite")
        db = second.size
    return db + upgrade.database_share(db, db)


def _rewrite(db: str, plan: dict, mtgc_home: str) -> int:
    prefix = mtgc_home.rstrip("/") + "/"
    changed = 0
    conn = sqlite3.connect(db)
    with closing(conn):
        for (table, col), items in plan.items():
            for old, _rel in items:
                *_dirs, new = old[len(prefix):].split("/")
                changed += conn.execute(f"UPDATE [{table}] SET [{col}] = ? WHERE [{col}] = ?", (new, old)).rowcount
        conn.commit()
    return changed


def _tenant_counts(db: str, tables) -> dict:
    conn = sqlite3.connect(f"file:{os.path.abspath(db)}?mode=ro", uri=True)
    with closing(conn):
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {t: conn.execute(f"SELECT COUNT(*) FROM [{t}]").fetchone()[0] if t in have else None for t in tables}


def _is_tenant_table(name: str) -> bool:
    # Catalogue objects (cards_fts and its FTS5 shadow tables, latest_prices) are not in a tenant file.
    shared = set(SHARED_TABLES) | set(SHARED_VIEWS) | set(SHARED_VIRTUAL)
    return name not in shared and not name.startswith(tuple(v + "_" for v in SHARED_VIRTUAL))


def _check_counts(db: str, manifest: dict) -> dict:
    wanted = {t: n for t, n in manifest["row_counts"].items() if _is_tenant_table(t)}
    got = _tenant_counts(db, wanted)
    bad = {t: (wanted[t], got[t]) for t in wanted if got[t] != wanted[t]}
    if bad:
        raise ArchiveError("row counts differ from the manifest (manifest, tenant): " + ", ".join(
            f"{t} {a} != {b}" for t, (a, b) in sorted(bad.items())))
    return got


def _all_tenant_counts(db: str) -> dict:
    conn = sqlite3.connect(f"file:{os.path.abspath(db)}?mode=ro", uri=True)
    with closing(conn):
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return _tenant_counts(db, sorted(n for n in names if _is_tenant_table(n)))


def _missing_printings(db: str, catalogue) -> tuple:
    """(rows, [printing_id, up to 20]) of `db`'s collection whose printing `catalogue` lacks.

    `catalogue` is a path, or None for the printings in `db` itself.
    """
    conn = sqlite3.connect(f"file:{os.path.abspath(db)}?mode=ro", uri=True)
    with closing(conn):
        schema = "main"
        if catalogue is not None:
            conn.execute("ATTACH DATABASE ? AS cat", (f"file:{os.path.abspath(catalogue)}?mode=ro",))
            schema = "cat"
        if not conn.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name='printings'").fetchone():
            return 0, []  # no catalogue anywhere: ensure_shared refuses with its own message
        where = f"printing_id NOT IN (SELECT printing_id FROM {schema}.printings)"
        rows = conn.execute(f"SELECT COUNT(*) FROM collection WHERE {where}").fetchone()[0]
        ids = [r[0] for r in conn.execute(
            f"SELECT DISTINCT printing_id FROM collection WHERE {where} ORDER BY printing_id LIMIT 20")]
        return rows, ids


def _refuse_missing_printings(db: str) -> None:
    shared = paths.shared_file()
    has_shared = shared.exists() and shared.stat().st_size > 0
    rows, ids = _missing_printings(db, str(shared) if has_shared else None)
    if rows:
        raise ArchiveError(
            f"{rows} collection rows name printings this instance's catalogue lacks "
            f"(printing_id, up to 20): {', '.join(ids)}; "
            "refresh the catalogue on this instance, then retry; nothing was written")


def _tar_add_bytes(tf, name: str, data: bytes) -> None:
    ti = tarfile.TarInfo(name)
    ti.size = len(data)
    tf.addfile(ti, io.BytesIO(data))


def reduce_archive(archive: str, out_dir, *, dry_run: bool = False,
                   report: Callable[[str], None] = _nothing) -> Path:
    """Reduce a full export-install archive to its tenant part, off the instance.

    Needs no MTGC_HOME, registry or shared file: the archive's own catalogue is
    the catalogue for the digest and the migration. The source is only read.
    """
    from mtg_collector.db.connection import open_connection
    from mtg_collector.db.schema import SCHEMA_VERSION, init_db

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = str(archive)
    name = Path(archive).name
    stem = name[:-len(".tar.gz")] if name.endswith(".tar.gz") else Path(name).stem
    target = out_dir / f"{stem}-reduced.tar.gz"
    scratch = Path(tempfile.mkdtemp(prefix="reduce-archive-", dir=out_dir))
    try:
        root = scratch / "archive"
        root.mkdir()
        manifest = extract(archive, root)
        archive_sha = _sha256(archive)
        extracted = str(root / "collection.sqlite")
        report(f"archive ok: schema {manifest['schema_version']}, {len(manifest['files'])} image files, "
               f"sha256 {archive_sha[:16]}")

        tenant = str(scratch / "tenant.sqlite")
        src = sqlite3.connect(f"file:{os.path.abspath(extracted)}?mode=ro", uri=True)
        with closing(src), closing(sqlite3.connect(tenant)) as out:
            src.backup(out)
        upgrade._prune_catalogue(tenant)
        before = _check_counts(tenant, manifest)
        report(f"tenant counts match the manifest ({len(before)} tables)")

        want = upgrade.collection_digest(extracted)
        got = upgrade.collection_digest(tenant, extracted)
        if want != got:
            raise ArchiveError(f"served collection differs after the catalogue prune ({want[:12]} != {got[:12]})")
        report(f"collection_view digest {got[:16]} matches")

        pre = _all_tenant_counts(tenant)
        conn = open_connection(tenant, extracted)
        with closing(conn):
            init_db(conn)
            conn.commit()
            conn.execute("PRAGMA journal_mode = DELETE")
        post = _all_tenant_counts(tenant)
        migration = {t: [pre.get(t), post.get(t)] for t in sorted(set(pre) | set(post)) if pre.get(t) != post.get(t)}
        report(f"row counts after migration to schema {SCHEMA_VERSION}: "
               + ", ".join(f"{t} {n}" for t, n in sorted(post.items())))
        for t, (a, b) in migration.items():
            report(f"migration changed {t}: {a} -> {b}")
        if dry_run:
            report(f"dry run: would write {target}")
            return target

        dbsize = os.path.getsize(tenant)
        reduced = {
            "format": FORMAT,
            "mtgc_home": manifest["mtgc_home"],
            "schema_version": SCHEMA_VERSION,
            "row_counts": post,
            "database": {"size": dbsize, "sha256": _sha256(tenant)},
            "files": manifest["files"],
            "reduced_from": {
                "archive": name,
                "sha256": archive_sha,
                "database": manifest.get("database"),
                "schema_version": manifest["schema_version"],
                "git_commit": manifest.get("git_commit"),
                "exported_at": manifest.get("exported_at"),
                "row_counts": manifest["row_counts"],
                "export_adjustments": manifest.get("export_adjustments"),
                "migration": migration,
            },
        }
        partial = out_dir / (target.name + ".partial")
        try:
            with tarfile.open(partial, "w:gz") as tf:
                _tar_add_bytes(tf, "manifest.json", json.dumps(reduced, indent=1).encode())
                tf.add(tenant, arcname="collection.sqlite")
                for f in manifest["files"]:
                    tf.add(root / f["path"], arcname=f["path"])
            os.replace(partial, target)
        finally:
            if partial.exists():
                partial.unlink()
        report(f"wrote {target}")
        return target
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _do_import(archive, handle, email, scratch, report, dry_run=False):
    root = scratch / "archive"
    root.mkdir()
    manifest = extract(archive, root, images=False)
    report(f"manifest ok: format {manifest['format']}, schema {manifest['schema_version']}, "
           f"{len(manifest['files'])} image files")
    reduced_from = manifest.get("reduced_from")
    if reduced_from is not None:
        from mtg_collector.db.schema import SCHEMA_VERSION

        if manifest["schema_version"] != SCHEMA_VERSION:
            raise ArchiveError(
                f"reduced at schema {manifest['schema_version']}, this release is {SCHEMA_VERSION}; "
                "run reduce-archive with this release")
    db = str(root / "collection.sqlite")
    # The manifest's counts describe the extracted file, before any migration.
    _check_counts(db, manifest)
    _refuse_missing_printings(db)
    listed = {f["path"] for f in manifest["files"]}
    plan = _plan_rewrites(db, manifest["mtgc_home"], listed)

    paths.validate_handle(handle)
    email = email.strip().lower()
    with closing(registry.open_registry()) as conn:
        if registry.resolve_identity(conn, email) is not None:
            raise ArchiveError(f"{email} is already bound to a tenant")
        database_id, outcome = upgrade.migrate_legacy(conn, handle, db, report=report)
        if outcome != "created":
            raise ArchiveError(f"tenant {handle} already exists; pick a new handle")
        try:
            tenant_db = str(paths.tenant_db_file(database_id))
            from mtg_collector.tenancy import images as image_store

            images = _put_images(archive, manifest, database_id, scratch / "put", dry_run=dry_run)
            rewritten = _rewrite(tenant_db, plan, manifest["mtgc_home"])
            counts = _all_tenant_counts(tenant_db) if reduced_from is None else _check_counts(tenant_db, manifest)
            held = images if dry_run else sum(len(image_store.names(database_id, k)) for k in image_store.KINDS)
            if images != len(manifest["files"]) or held != len(manifest["files"]):
                raise ArchiveError(f"image count {held} != manifest {len(manifest['files'])}")
            registry.add_identity(conn, handle, email)
        except BaseException:
            registry.detach_tenant(conn, handle)
            registry.purge_tenant(conn, handle)
            raise
    report(f"paths rewritten: {rewritten}")
    report(f"images: {held} of {len(manifest['files'])}")
    for t, n in sorted(counts.items()):
        report(f"rows {t}: {n} (manifest {manifest['row_counts'].get(t)})")
    if reduced_from is not None:
        report(f"reduced from sha256 {reduced_from['sha256']}")
        report(f"original row counts: {reduced_from['row_counts']}")
        report(f"migration changes: {reduced_from['migration']}")
    return database_id


def import_archive(archive: str, handle: str, email: str, *, dry_run: bool = False,
                   report: Callable[[str], None] = _nothing) -> str:
    """Import `archive` as tenant `handle` bound to `email`. Returns the new database_id.

    Images are read into memory and put into the tenant's S3 prefix several at a time, never written to local disk. Dry-run does
    the same against a scratch home holding a copy of the registry and a link to
    the shared catalogue, reads and verifies every image, puts none, and removes
    the scratch afterwards.
    """
    real_home = paths.home()
    paths.ensure_private_dir(real_home)
    where = str(real_home) if not dry_run else tempfile.gettempdir()
    need, free = required_bytes(archive), shutil.disk_usage(where).free
    if need > free:
        raise ArchiveError(
            f"import-archive needs {need / GIB:.1f} G, has {free / GIB:.1f} G free on {where}; "
            "free space and retry (nothing was written)")
    scratch = Path(tempfile.mkdtemp(prefix="import-archive-", dir=real_home if not dry_run else None))
    saved = os.environ.get("MTGC_HOME")
    try:
        if dry_run:
            os.environ["MTGC_HOME"] = str(scratch / "home")
            (scratch / "home").mkdir()
            reg = real_home / paths.REGISTRY_FILE
            if reg.exists():
                src = sqlite3.connect(f"file:{reg}?mode=ro", uri=True)
                with closing(src), closing(sqlite3.connect(scratch / "home" / paths.REGISTRY_FILE)) as out:
                    src.backup(out)
            shared = real_home / paths.SHARED_FILE
            if shared.exists() and shared.stat().st_size > 0:
                os.symlink(shared, scratch / "home" / paths.SHARED_FILE)
            report(f"dry run against scratch home {scratch / 'home'}")
        return _do_import(archive, handle, email, scratch, report, dry_run)
    finally:
        if saved is None:
            os.environ.pop("MTGC_HOME", None)
        else:
            os.environ["MTGC_HOME"] = saved
        shutil.rmtree(scratch, ignore_errors=True)
