"""Move a tenant's local images into S3, verified and re-runnable (sp-tpgwpi).

Per file: upload through `images.put`, confirm the ETag S3 returns equals the local
file's MD5 (the object is never read back), rewrite every row naming it to the
bare filename in one transaction, commit, and only then delete the local file. A
file that is missing, in conflict, or whose name cannot be an S3 key keeps its rows.
A second run finds every moved file already there and rewrites nothing.
"""

import hashlib
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from mtg_collector.db import registry
from mtg_collector.tenancy import images, paths
from mtg_collector.tenancy.archive import PATH_COLUMNS

LEGACY_DIRS = {"ingest": "ingest_images", "source": "source_images"}
_KIND_BY_DIRNAME = {
    "ingest_images": "ingest", "ingest": "ingest",
    "source_images": "source", "source": "source",
}


@dataclass
class Summary:
    uploaded: int = 0
    already_there: int = 0
    conflict: int = 0
    missing: int = 0
    unreferenced: int = 0
    unclassified: int = 0
    invalid: int = 0
    rows_rewritten: int = 0
    lines: list = field(default_factory=list)


def _classify(value: str, column_kind: str):
    """(kind, name) for a stored value, or (None, reason) when it cannot be placed."""
    if "/" not in value:
        return column_kind, value
    parent = value.rstrip("/").split("/")[-2] if value.count("/") >= 1 else ""
    kind = _KIND_BY_DIRNAME.get(parent)
    if kind is None:
        return None, "unclassified"
    return kind, value.rsplit("/", 1)[1]


def _gather(db: Path):
    """{(kind, name): {(table, col, value): row_count}}, plus values left alone."""
    wanted: dict = {}
    left: list = []
    sources = [("ingest_images", "stored_name", "ingest")] + [
        (t, c, "source" if (t, c) == ("collection", "source_image") else "ingest")
        for t, c in PATH_COLUMNS
    ]
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    with closing(conn):
        for table, col, column_kind in sources:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            for value, n in conn.execute(
                f"SELECT [{col}], COUNT(*) FROM [{table}] WHERE [{col}] IS NOT NULL AND [{col}] != '' GROUP BY [{col}]"
            ):
                kind, name = _classify(value, column_kind)
                if kind is None:
                    left.append(("unclassified", value, table, col, n))
                    continue
                try:
                    images._check_name(name)
                except ValueError:
                    left.append(("invalid", value, table, col, n))
                    continue
                wanted.setdefault((kind, name), {})[(table, col, value)] = n
    return wanted, left


def _find_local(tenant_id: str, kind: str, name: str, values, extra_source: Optional[Path]):
    """(path, deletable) for the first place the file is, else None."""
    for value in sorted(values):
        if value.startswith("/") and Path(value).is_file():
            return Path(value), True
    layout = paths.tenant_ingest_dir(tenant_id) if kind == "ingest" else paths.tenant_source_dir(tenant_id)
    for candidate in (layout / name, paths.home() / LEGACY_DIRS[kind] / name):
        if candidate.is_file():
            return candidate, True
    if extra_source is not None and (extra_source / name).is_file():
        return extra_source / name, False
    return None


def _rows_text(rows: dict) -> str:
    by: dict = {}
    for (table, col, _), n in rows.items():
        by[f"{table}.{col}"] = by.get(f"{table}.{col}", 0) + n
    return ", ".join(f"{k}={n}" for k, n in sorted(by.items()))


def _md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def migrate(handle: str, *, extra_source=None, dry_run: bool = False,
            report: Callable[[str], None] = print) -> Summary:
    with closing(registry.open_registry(create=False)) as rconn:
        tenant_id = registry.find_tenant(rconn, handle)["database_id"]
    extra = Path(extra_source) if extra_source else None
    db = paths.tenant_db_file(tenant_id)
    wanted, left = _gather(db)
    summary = Summary()

    def emit(status: str, label: str, rows_text: str):
        line = f"{status:<12} {label}  {rows_text}".rstrip()
        summary.lines.append(line)
        report(line)

    for status, value, table, col, n in left:
        setattr(summary, status, getattr(summary, status) + 1)
        emit(status, value, f"{table}.{col}={n}")

    conn = None if dry_run else sqlite3.connect(db, timeout=30)

    def finish(status: str, label: str, name: str, rows: dict, path, deletable: bool):
        """Rewrite this file's rows in their own transaction, then delete the local file."""
        if not dry_run:
            changed = 0
            with conn:
                for (table, col, value), _n in rows.items():
                    if value != name:
                        changed += conn.execute(
                            f"UPDATE [{table}] SET [{col}] = ? WHERE [{col}] = ?", (name, value)
                        ).rowcount
            summary.rows_rewritten += changed
            if deletable:
                path.unlink()
        if status == "uploaded":
            summary.uploaded += 1
        else:
            summary.already_there += 1
        emit(status, label, _rows_text(rows))

    try:
        located = {}
        for (kind, name) in sorted(wanted):
            rows = wanted[(kind, name)]
            located[(kind, name)] = _find_local(tenant_id, kind, name, {v for (_, _, v) in rows}, extra)
        stored_etags = images.etags(tenant_id, sorted(wanted))
        uploads: dict = {}
        for (kind, name) in sorted(wanted):
            rows = wanted[(kind, name)]
            label = f"{kind}/{name}"
            found = located[(kind, name)]
            stored = stored_etags[(kind, name)]
            if found is None:
                # Nothing local to compare. Only rows already bare, naming an object S3 holds
                # (a bare ingest-column value may have been a source image: try that kind too),
                # are a finished earlier run; a path row stays missing, untouched.
                bare = all("/" not in v for (_, _, v) in rows)
                other = [k for k in images.KINDS if k != kind]
                if bare and stored is None and rows and images.exists(tenant_id, other[0], name):
                    kind, label, stored = other[0], f"{other[0]}/{name}", ""
                if not (bare and stored is not None):
                    summary.missing += 1
                    emit("missing", label, _rows_text(rows))
                    continue
                finish("already there", label, name, rows, None, False)
                continue
            path, deletable = found
            md5 = _md5(path)
            if stored is not None:
                if stored != md5:
                    summary.conflict += 1
                    emit("conflict", label, _rows_text(rows))
                    continue
                finish("already there", label, name, rows, path, deletable)
            elif dry_run:
                finish("uploaded", label, name, rows, path, deletable)
            else:
                uploads[(kind, name)] = (label, rows, path, deletable, md5)
        for kind, name, got in images.put_many(
            tenant_id, ((k, n, uploads[(k, n)][2]) for (k, n) in uploads)
        ):
            label, rows, path, deletable, md5 = uploads[(kind, name)]
            if got != md5:
                raise images.ImageStoreUnavailable(
                    f"{label}: the stored object does not match {path}; rows left untouched"
                )
            finish("uploaded", label, name, rows, path, deletable)
    finally:
        if conn is not None:
            conn.close()

    layout_dirs = [
        (paths.tenant_ingest_dir(tenant_id), "ingest"), (paths.tenant_source_dir(tenant_id), "source"),
        (paths.home() / LEGACY_DIRS["ingest"], "ingest"), (paths.home() / LEGACY_DIRS["source"], "source"),
    ]
    for d, kind in layout_dirs:
        if d.is_dir():
            for f in sorted(d.iterdir()):
                if f.is_file() and (kind, f.name) not in wanted:
                    summary.unreferenced += 1
                    emit("unreferenced", f"{kind}/{f.name}", f"in {d}")
    if not dry_run:
        for d, _ in layout_dirs + [(paths.tenant_files_dir(tenant_id), "")]:
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
    report(
        f"{summary.uploaded} uploaded, {summary.already_there} already there, {summary.conflict} conflict, "
        f"{summary.missing} missing, {summary.unreferenced} unreferenced, "
        f"{summary.unclassified + summary.invalid} left, {summary.rows_rewritten} rows rewritten"
        + (" (dry run)" if dry_run else "")
    )
    return summary
